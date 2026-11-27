"""应用装配。

界面层和测试只依赖 :class:`Application`：它持有数据库和时钟，创建各个
服务，并把常用的组合操作（登录后解析会话、跑后台任务）包一层。
"""

from __future__ import annotations

from datetime import datetime

from xianchangtong.domain.clock import Clock, SystemClock
from xianchangtong.domain.enums import Role
from xianchangtong.domain.models import Actor
from xianchangtong.infra.database import Database
from xianchangtong.services.audit import AuditService
from xianchangtong.services.auth import AuthService
from xianchangtong.services.booking import BookingService
from xianchangtong.services.common import RequestLedger
from xianchangtong.services.event import EventService
from xianchangtong.services.notifications import NoticeService
from xianchangtong.services.reporting import ReportingService
from xianchangtong.services.scheduler import SchedulerService
from xianchangtong.services.ticketing import TicketingService


class Application:
    """现场通应用的组合根。"""

    def __init__(self, db_path: str = ":memory:", clock: Clock | None = None) -> None:
        self.db = Database(db_path)
        self.clock: Clock = clock or SystemClock()
        self.audit = AuditService(self.db, self.clock)
        self.ledger = RequestLedger(self.db)
        self.auth = AuthService(self.db, self.clock, self.audit)
        self.ticketing = TicketingService(self.db, self.clock, self.audit)
        self.events = EventService(self.db, self.clock, self.audit)
        self.booking = BookingService(
            self.db, self.clock, self.audit, self.ledger, self.ticketing
        )
        self.reporting = ReportingService(self.db, self.clock, self.audit)
        self.notices = NoticeService(self.db, self.clock)
        self.scheduler = SchedulerService(self.db, self.clock, self.audit, self.booking)

    def login(self, nickname: str, password: str) -> tuple[str, Actor]:
        """登录并返回令牌与操作者视图。"""
        session = self.auth.login(nickname, password)
        actor = self.auth.resolve(session.token)
        return session.token, actor

    def actor(self, token: str) -> Actor:
        """把令牌解析成操作者。"""
        return self.auth.resolve(token)

    def grant_role(
        self,
        admin: Actor,
        nickname: str,
        role: Role,
        event_id: int | None = None,
        session_id: int | None = None,
    ) -> None:
        """按昵称授权，方便脚本和演示使用。"""
        account = self.db.query_one(
            "SELECT id FROM accounts WHERE nickname = ? COLLATE NOCASE",
            (nickname,),
        )
        if account is None:
            raise ValueError(f"账号不存在: {nickname}")
        self.auth.grant(admin, int(account["id"]), role, event_id, session_id)

    def bootstrap_admin(self, nickname: str = "admin") -> bool:
        """把首个账号提升为平台管理员，只在系统还没有管理员时生效。"""
        row = self.db.query_one(
            "SELECT * FROM accounts WHERE nickname = ? COLLATE NOCASE", (nickname,)
        )
        if row is None:
            raise ValueError(f"账号不存在: {nickname}")
        account = self.auth.accounts.by_nickname(nickname)
        assert account is not None
        return self.auth.ensure_initial_admin(account)

    def run_jobs(self) -> dict[str, int]:
        """执行到期的后台任务。"""
        return self.scheduler.run_due()

    def close(self) -> None:
        """关闭数据库连接。"""
        self.db.close()

    def now(self) -> datetime:
        """应用当前时间，界面展示与业务判断共用。"""
        return self.clock.now()
