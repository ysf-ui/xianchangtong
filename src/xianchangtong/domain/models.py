"""领域模型。

模型只保存数据和小范围的派生规则（例如授权是否覆盖某个活动、报名状态
是否占用配额）。真正的写入约束放在服务层和数据库约束里，避免模型变成
第二套业务逻辑。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from xianchangtong.domain.enums import (
    AuditResult,
    EnrollmentStatus,
    EventStatus,
    JobStatus,
    JobType,
    NoticeKind,
    ReviewStatus,
    Role,
    TicketStatus,
)


@dataclass(frozen=True)
class Account:
    """账号。密码只保存 PBKDF2 摘要和盐。"""

    id: int
    code: str
    nickname: str
    password_hash: str
    password_salt: str
    is_active: bool
    created_at: datetime


@dataclass(frozen=True)
class LoginSession:
    """登录会话。退出即写入撤销时间，之后校验一律失败。"""

    id: int
    token: str
    account_id: int
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None

    def is_valid(self, now: datetime) -> bool:
        """会话是否仍可用的粗判，服务层还会再查账号状态。"""
        return self.revoked_at is None and now < self.expires_at


@dataclass(frozen=True)
class Grant:
    """角色授权。组织者绑定活动，检票员绑定场次，管理员不绑定资源。"""

    id: int
    account_id: int
    role: Role
    event_id: int | None
    session_id: int | None
    granted_by: int | None
    granted_at: datetime
    revoked_at: datetime | None

    def is_active(self) -> bool:
        """授权是否仍在生效。"""
        return self.revoked_at is None

    def covers_event(self, event_id: int) -> bool:
        """该授权是否覆盖指定活动。"""
        if not self.is_active():
            return False
        if self.role is Role.PLATFORM_ADMIN:
            return True
        return self.role is Role.ORGANIZER and self.event_id == event_id

    def covers_session(self, session_id: int) -> bool:
        """该授权是否覆盖指定场次。平台管理员不自动获得验票权。"""
        if not self.is_active():
            return False
        return self.role is Role.GATE and self.session_id == session_id


@dataclass(frozen=True)
class Event:
    """活动。状态按草稿、待审核、审核通过、已发布流转。"""

    id: int
    code: str
    organizer_id: int
    category: str
    city: str
    status: EventStatus
    current_version: int
    public_revision_id: int | None
    created_at: datetime
    published_at: datetime | None = None
    canceled_at: datetime | None = None
    cancel_reason: str | None = None


@dataclass(frozen=True)
class Revision:
    """活动版本。只承载标题和简介，时间地点配额在发布时锁定。"""

    id: int
    event_id: int
    version: int
    title: str
    description: str
    review_status: ReviewStatus
    review_reason: str | None
    submitted_at: datetime | None
    reviewed_by: int | None
    reviewed_at: datetime | None
    created_at: datetime


@dataclass(frozen=True)
class EventSession:
    """场次。报名窗口与举办时间都挂在这里。"""

    id: int
    event_id: int
    sequence_no: int
    venue: str
    capacity: int
    open_at: datetime
    deadline: datetime
    starts_at: datetime
    ends_at: datetime


@dataclass(frozen=True)
class Tier:
    """票种。``next_queue_number`` 只在锁内自增，保证队号不重号。"""

    id: int
    session_id: int
    name: str
    quota: int
    next_queue_number: int
    created_at: datetime


@dataclass(frozen=True)
class Enrollment:
    """报名记录。撤回后重新申请会新建一条，历史记录不改回有效。"""

    id: int
    code: str
    account_id: int
    event_id: int
    session_id: int
    tier_id: int
    status: EnrollmentStatus
    queue_number: int | None
    withdrawal_reason: str | None
    title_snapshot: str
    tier_snapshot: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class Ticket:
    """电子票。``opaque_code`` 由服务端随机生成，不可由报名编号推导。"""

    id: int
    enrollment_id: int
    opaque_code: str
    status: TicketStatus
    issued_at: datetime


@dataclass(frozen=True)
class CheckIn:
    """首次验票事实。报名取消后仍保留。"""

    id: int
    enrollment_id: int
    scanner_id: int
    checked_in_at: datetime


@dataclass(frozen=True)
class Notice:
    """站内通知。``dedup_key`` 保证同一件事只出现一条可见记录。"""

    id: int
    kind: NoticeKind
    recipient_id: int
    event_id: int
    session_id: int
    enrollment_id: int
    occurred_at: datetime
    dedup_key: str
    read_at: datetime | None


@dataclass(frozen=True)
class AuditRecord:
    """审计记录。只写不改，查询端不提供修改入口。"""

    id: int
    actor_id: int | None
    action: str
    target_type: str
    target_id: int | None
    event_id: int | None
    request_id: str | None
    result: AuditResult
    reason: str | None
    state_change: str | None
    created_at: datetime


@dataclass(frozen=True)
class Job:
    """持久任务。失败后按 5 秒退避重试，重试前重新校验业务前提。"""

    id: int
    type: JobType
    business_ref: int
    status: JobStatus
    attempts: int
    next_run_at: datetime
    last_error: str | None
    created_at: datetime
    updated_at: datetime
    payload: str | None = None


@dataclass(frozen=True)
class RequestRecord:
    """请求记录。标识、操作者、载荷摘要三者一起决定能否重放。"""

    id: int
    request_id: str
    operation: str
    actor_id: int
    payload_digest: str
    result_json: str
    created_at: datetime


@dataclass(frozen=True)
class Actor:
    """一次调用里的操作者视图：账号、会话和当前有效授权。"""

    account: Account
    token: str
    grants: tuple[Grant, ...] = field(default_factory=tuple)

    @property
    def account_id(self) -> int:
        """账号主键。"""
        return self.account.id

    @property
    def is_platform_admin(self) -> bool:
        """是否为平台管理员。"""
        return any(
            grant.role is Role.PLATFORM_ADMIN and grant.is_active()
            for grant in self.grants
        )

    @property
    def role_labels(self) -> tuple[str, ...]:
        """界面展示用的角色名，去重并保持顺序。"""
        labels: list[str] = []
        for grant in self.grants:
            if not grant.is_active() or grant.role.label in labels:
                continue
            labels.append(grant.role.label)
        return tuple(labels)

    def organize_event_ids(self) -> set[int]:
        """当前账号被授权的活动集合。"""
        return {
            grant.event_id
            for grant in self.grants
            if grant.role is Role.ORGANIZER
            and grant.is_active()
            and grant.event_id is not None
        }

    def gate_session_ids(self) -> set[int]:
        """当前账号被授权的场次集合。"""
        return {
            grant.session_id
            for grant in self.grants
            if grant.role is Role.GATE
            and grant.is_active()
            and grant.session_id is not None
        }

    def can_manage_event(self, event_id: int) -> bool:
        """能否维护某个活动。"""
        return self.is_platform_admin or event_id in self.organize_event_ids()

    def can_scan_session(self, session_id: int) -> bool:
        """能否核验某个场次。管理员需要额外获得检票授权。"""
        return session_id in self.gate_session_ids()
