"""身份、会话与角色授权服务。"""

from __future__ import annotations

import secrets
from datetime import timedelta

from xianchangtong.domain.clock import Clock
from xianchangtong.domain.enums import AuditResult, Role
from xianchangtong.domain.errors import (
    AuthenticationError,
    NotFound,
    PermissionDenied,
    StateConflict,
    ValidationError,
)
from xianchangtong.domain.models import Account, Actor, LoginSession
from xianchangtong.infra.database import Database
from xianchangtong.infra.repositories import (
    AccountRepository,
    EventRepository,
    EventSessionRepository,
    GrantRepository,
    SessionRepository,
)
from xianchangtong.services.audit import AuditService
from xianchangtong.services.common import (
    hash_password,
    new_salt,
    verify_password,
)

SESSION_HOURS = 12
NICKNAME_MIN = 2
NICKNAME_MAX = 20
PASSWORD_MIN = 6


class AuthService:
    """注册、登录、退出与会话校验。"""

    def __init__(self, db: Database, clock: Clock, audit: AuditService) -> None:
        self.db = db
        self.clock = clock
        self.audit = audit
        self.accounts = AccountRepository(db)
        self.sessions = SessionRepository(db)
        self.grants = GrantRepository(db)
        self.events = EventRepository(db)
        self.event_sessions = EventSessionRepository(db)

    def register(self, nickname: str, password: str) -> Account:
        """注册参与者账号。工作角色由管理员另行授权。"""
        clean = nickname.strip()
        if not NICKNAME_MIN <= len(clean) <= NICKNAME_MAX:
            raise ValidationError(
                f"账号长度需要在 {NICKNAME_MIN}-{NICKNAME_MAX} 个字符之间"
            )
        if len(password) < PASSWORD_MIN:
            raise ValidationError(f"密码至少 {PASSWORD_MIN} 位")
        if self.accounts.by_nickname(clean) is not None:
            raise StateConflict("该账号已被注册")
        salt = new_salt()
        with self.db.transaction():
            account = self.accounts.create(
                nickname=clean,
                password_hash=hash_password(password, salt),
                password_salt=salt,
                now=self.clock.now(),
            )
            self.audit.write(
                actor_id=account.id,
                action="ACCOUNT_REGISTER",
                target_type="account",
                target_id=account.id,
                result=AuditResult.SUCCESS,
                state_change="新建参与者账号",
            )
        return account

    def login(self, nickname: str, password: str) -> LoginSession:
        """校验凭据并建立会话。失败也会记审计。"""
        account = self.accounts.by_nickname(nickname.strip())
        if account is None or not verify_password(
            password, account.password_salt, account.password_hash
        ):
            self.audit.record_now(
                actor_id=None if account is None else account.id,
                action="SESSION_LOGIN",
                target_type="account",
                target_id=None if account is None else account.id,
                result=AuditResult.FAILED,
                reason="账号或密码错误",
            )
            raise AuthenticationError("账号或密码错误")
        if not account.is_active:
            self.audit.record_now(
                actor_id=account.id,
                action="SESSION_LOGIN",
                target_type="account",
                target_id=account.id,
                result=AuditResult.DENIED,
                reason="账号已停用",
            )
            raise PermissionDenied("账号已停用")
        now = self.clock.now()
        token = secrets.token_urlsafe(24)
        with self.db.transaction():
            session = self.sessions.create(
                account_id=account.id,
                token=token,
                created_at=now,
                expires_at=now + timedelta(hours=SESSION_HOURS),
            )
            self.audit.write(
                actor_id=account.id,
                action="SESSION_LOGIN",
                target_type="session",
                target_id=session.id,
                result=AuditResult.SUCCESS,
                state_change="建立会话",
            )
        return session

    def logout(self, token: str) -> None:
        """撤销当前会话。撤销后该令牌立即失效。"""
        session = self.sessions.by_token(token)
        if session is None:
            raise AuthenticationError("会话不存在")
        now = self.clock.now()
        with self.db.transaction():
            self.sessions.revoke(session.id, now)
            self.audit.write(
                actor_id=session.account_id,
                action="SESSION_LOGOUT",
                target_type="session",
                target_id=session.id,
                result=AuditResult.SUCCESS,
                state_change="撤销会话",
            )

    def resolve(self, token: str) -> Actor:
        """把令牌解析成操作者视图。"""
        session = self.sessions.by_token(token)
        if session is None:
            raise AuthenticationError("请先登录")
        account = self.accounts.by_id(session.account_id)
        if account is None or not account.is_active:
            raise AuthenticationError("账号不可用")
        if not session.is_valid(self.clock.now()):
            raise AuthenticationError("会话已过期或被撤销，请重新登录")
        grants = tuple(self.grants.active_for_account(account.id))
        return Actor(account=account, token=token, grants=grants)

    def ensure_initial_admin(self, account: Account) -> bool:
        """初始化首个平台管理员。

        系统刚部署时没有管理员，谁也无法授权。这里允许把第一个账号提升为
        平台管理员，但只在平台还没有任何有效管理员授权时生效，之后想加管理
        员仍然要走正常的授权流程。
        """
        existing = int(
            self.db.scalar(
                """
                SELECT COUNT(*) FROM grants
                WHERE role = 'PLATFORM_ADMIN' AND revoked_at IS NULL
                """
            )
            or 0
        )
        if existing:
            return False
        now = self.clock.now()
        with self.db.transaction():
            self.grants.create(
                account_id=account.id,
                role=Role.PLATFORM_ADMIN,
                event_id=None,
                session_id=None,
                granted_by=account.id,
                now=now,
            )
            self.audit.write(
                actor_id=account.id,
                action="ADMIN_BOOTSTRAP",
                target_type="account",
                target_id=account.id,
                result=AuditResult.SUCCESS,
                state_change="初始化首个平台管理员",
            )
        return True

    def grant(
        self,
        actor: Actor,
        account_id: int,
        role: Role,
        event_id: int | None = None,
        session_id: int | None = None,
    ) -> None:
        """授予工作角色。只有平台管理员可以操作。"""
        if not actor.is_platform_admin:
            self.audit.record_now(
                actor_id=actor.account_id,
                action="GRANT_CREATE",
                target_type="account",
                target_id=account_id,
                result=AuditResult.DENIED,
                reason="非管理员尝试授权",
            )
            raise PermissionDenied("只有平台管理员可以授予角色")
        target = self.accounts.by_id(account_id)
        if target is None:
            raise NotFound("目标账号不存在")
        if role is Role.ORGANIZER:
            if event_id is None:
                raise ValidationError("组织者授权必须指定活动")
            if self.events.by_id(event_id) is None:
                raise NotFound("活动不存在")
            session_id = None
        elif role is Role.GATE:
            if session_id is None:
                raise ValidationError("检票员授权必须指定场次")
            if self.event_sessions.by_id(session_id) is None:
                raise NotFound("场次不存在")
            event_id = None
        elif role in (Role.PLATFORM_ADMIN, Role.PARTICIPANT):
            if event_id is not None or session_id is not None:
                raise ValidationError("该角色不绑定具体资源")
        else:
            raise ValidationError("未知角色")
        if any(
            grant.role is role
            and grant.event_id == event_id
            and grant.session_id == session_id
            for grant in self.grants.active_for_account(account_id)
        ):
            raise StateConflict("该授权已存在")
        now = self.clock.now()
        with self.db.transaction():
            self.grants.create(
                account_id=account_id,
                role=role,
                event_id=event_id,
                session_id=session_id,
                granted_by=actor.account_id,
                now=now,
            )
            self.audit.write(
                actor_id=actor.account_id,
                action="GRANT_CREATE",
                target_type="account",
                target_id=account_id,
                result=AuditResult.SUCCESS,
                reason=f"授予 {role.label}",
                state_change="新增角色授权",
                event_id=event_id,
            )

    def revoke_grant(self, actor: Actor, grant_id: int) -> None:
        """撤销授权。"""
        if not actor.is_platform_admin:
            raise PermissionDenied("只有平台管理员可以撤销角色")
        grant = self.grants.by_id(grant_id)
        if grant is None or not grant.is_active():
            raise NotFound("授权不存在或已撤销")
        with self.db.transaction():
            self.grants.revoke(grant_id, self.clock.now())
            self.audit.write(
                actor_id=actor.account_id,
                action="GRANT_REVOKE",
                target_type="grant",
                target_id=grant_id,
                result=AuditResult.SUCCESS,
                reason=f"撤销 {grant.role.label}",
                state_change="撤销角色授权",
                event_id=grant.event_id,
            )

    def list_grants(
        self, actor: Actor, account_id: int | None = None
    ) -> list[dict[str, object]]:
        """列出授权。管理员可看全部，其他账号只能看自己的。"""
        if (
            account_id is not None
            and account_id != actor.account_id
            and not actor.is_platform_admin
        ):
            raise PermissionDenied("只能查看自己的授权")
        return self.grants.list_view(account_id)

    def list_accounts(self, actor: Actor, keyword: str = "") -> list[Account]:
        """管理员按账号或编号检索用户。"""
        if not actor.is_platform_admin:
            raise PermissionDenied("需要平台管理员权限")
        items = self.accounts.list_all()
        if not keyword:
            return items
        lowered = keyword.lower()
        return [
            account
            for account in items
            if lowered in account.nickname.lower() or lowered in account.code.lower()
        ]
