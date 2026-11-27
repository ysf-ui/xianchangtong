"""领域异常。

所有可预期的业务失败都抛 :class:`DomainError` 的子类，由界面层统一翻译成
中文提示。异常上带 ``code`` 与面向用户的 ``reason``，审计模块直接复用，
避免在服务层和界面层各写一套错误文案。
"""

from __future__ import annotations


class DomainError(Exception):
    """业务失败的基类。"""

    code = "DOMAIN_ERROR"
    default_reason = "操作未完成"

    def __init__(self, reason: str | None = None) -> None:
        self.reason = reason or self.default_reason
        super().__init__(self.reason)

    def as_dict(self) -> dict[str, str]:
        """返回可直接交给界面展示的结构。"""
        return {"code": self.code, "reason": self.reason}


class ValidationError(DomainError):
    """输入不合法，例如时间顺序颠倒、票种配额超出容量。"""

    code = "VALIDATION_ERROR"
    default_reason = "输入不合法"


class AuthenticationError(DomainError):
    """未登录、会话过期或凭据错误。"""

    code = "AUTHENTICATION_ERROR"
    default_reason = "请先登录"


class PermissionDenied(DomainError):
    """已登录但没有该操作所需的角色或资源范围。"""

    code = "PERMISSION_DENIED"
    default_reason = "没有操作权限"


class NotFound(DomainError):
    """对象不存在或当前用户看不到。"""

    code = "NOT_FOUND"
    default_reason = "对象不存在"


class StateConflict(DomainError):
    """当前状态不允许该操作，例如草稿未通过审核就发布。"""

    code = "STATE_CONFLICT"
    default_reason = "当前状态不允许该操作"


class CapacityExceeded(DomainError):
    """票种配额已满。"""

    code = "CAPACITY_EXCEEDED"
    default_reason = "该票种已满额"


class DeadlinePassed(DomainError):
    """报名或撤回超出时间窗口。"""

    code = "DEADLINE_PASSED"
    default_reason = "已超过截止时间"


class IdempotencyConflict(DomainError):
    """同一个请求标识被用于不同的操作或不同的载荷。"""

    code = "IDEMPOTENCY_CONFLICT"
    default_reason = "请求标识已被其他操作使用"
