"""业务枚举。

状态名与实验二 UML 图、界面文案一一对应；中文只出现在 ``label`` 上，
数据库里保存的是稳定的英文代码，这样改文案不会影响历史数据。
"""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    """授权角色。"""

    PARTICIPANT = "PARTICIPANT"
    ORGANIZER = "ORGANIZER"
    GATE = "GATE"
    PLATFORM_ADMIN = "PLATFORM_ADMIN"

    @property
    def label(self) -> str:
        """返回界面使用的中文名。"""
        return {
            Role.PARTICIPANT: "参与者",
            Role.ORGANIZER: "组织者",
            Role.GATE: "检票员",
            Role.PLATFORM_ADMIN: "平台管理员",
        }[self]


class EventStatus(StrEnum):
    """活动状态。"""

    DRAFT = "DRAFT"
    PENDING_REVIEW = "PENDING_REVIEW"
    APPROVED = "APPROVED"
    PUBLISHED = "PUBLISHED"
    CANCELED = "CANCELED"

    @property
    def label(self) -> str:
        """返回界面使用的中文名。"""
        return {
            EventStatus.DRAFT: "草稿",
            EventStatus.PENDING_REVIEW: "待审核",
            EventStatus.APPROVED: "审核通过",
            EventStatus.PUBLISHED: "已发布",
            EventStatus.CANCELED: "已取消",
        }[self]


class ReviewStatus(StrEnum):
    """版本审核状态。"""

    DRAFT = "DRAFT"
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"

    @property
    def label(self) -> str:
        """返回界面使用的中文名。"""
        return {
            ReviewStatus.DRAFT: "草稿",
            ReviewStatus.PENDING: "待审核",
            ReviewStatus.APPROVED: "已通过",
            ReviewStatus.REJECTED: "已驳回",
        }[self]


class EnrollmentStatus(StrEnum):
    """报名生命周期，与状态图一致。"""

    WAITLISTED = "WAITLISTED"
    CONFIRMED = "CONFIRMED"
    CHECKED_IN = "CHECKED_IN"
    WITHDRAWN = "WITHDRAWN"
    ABSENT = "ABSENT"
    CANCELED = "CANCELED"

    @property
    def label(self) -> str:
        """返回界面使用的中文名。"""
        return {
            EnrollmentStatus.WAITLISTED: "候补中",
            EnrollmentStatus.CONFIRMED: "已确认",
            EnrollmentStatus.CHECKED_IN: "已验票",
            EnrollmentStatus.WITHDRAWN: "已撤回",
            EnrollmentStatus.ABSENT: "缺席",
            EnrollmentStatus.CANCELED: "已取消",
        }[self]

    @property
    def is_active(self) -> bool:
        """是否仍占用用户在同一场次的报名唯一名额。"""
        return self in {
            EnrollmentStatus.WAITLISTED,
            EnrollmentStatus.CONFIRMED,
            EnrollmentStatus.CHECKED_IN,
        }

    @property
    def occupies_quota(self) -> bool:
        """是否占用票种配额。

        候补不占名额；确认、验票成功和缺席都保留历史占用，这样统计时
        不需要再按状态回算。
        """
        return self in {
            EnrollmentStatus.CONFIRMED,
            EnrollmentStatus.CHECKED_IN,
            EnrollmentStatus.ABSENT,
        }


class TicketStatus(StrEnum):
    """电子票状态。"""

    ACTIVE = "ACTIVE"
    USED = "USED"
    VOID = "VOID"

    @property
    def label(self) -> str:
        """返回界面使用的中文名。"""
        return {
            TicketStatus.ACTIVE: "有效",
            TicketStatus.USED: "已使用",
            TicketStatus.VOID: "已失效",
        }[self]


class NoticeKind(StrEnum):
    """站内通知类型。"""

    CONFIRMED = "CONFIRMED"
    PROMOTED = "PROMOTED"
    CANCELED = "CANCELED"

    @property
    def label(self) -> str:
        """返回界面使用的中文名。"""
        return {
            NoticeKind.CONFIRMED: "报名确认",
            NoticeKind.PROMOTED: "候补递补",
            NoticeKind.CANCELED: "活动取消",
        }[self]


class JobType(StrEnum):
    """持久任务类型。"""

    PROMOTE = "PROMOTE"
    EXPIRE_WAITLIST = "EXPIRE_WAITLIST"
    MARK_ABSENT = "MARK_ABSENT"
    DELIVER_NOTICE = "DELIVER_NOTICE"


class JobStatus(StrEnum):
    """持久任务状态。"""

    PENDING = "PENDING"
    DONE = "DONE"
    FAILED = "FAILED"


class AuditResult(StrEnum):
    """审计结果。"""

    SUCCESS = "SUCCESS"
    DENIED = "DENIED"
    FAILED = "FAILED"

    @property
    def label(self) -> str:
        """返回界面使用的中文名。"""
        return {
            AuditResult.SUCCESS: "成功",
            AuditResult.DENIED: "拒绝",
            AuditResult.FAILED: "失败",
        }[self]


class CheckInKind(StrEnum):
    """验票结果类型。"""

    ACCEPTED = "ACCEPTED"
    REPEATED = "REPEATED"
    REJECTED = "REJECTED"
