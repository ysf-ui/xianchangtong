"""权限判断。

这些函数只做纯判断，不读数据库；需要的授权集合已经挂在 :class:`Actor` 上。
好处是判断规则集中在一处，界面上的按钮显隐和命令行的失败提示引用同一套
规则，不会出现“界面能点、服务层拒绝”的分歧。
"""

from __future__ import annotations

from xianchangtong.domain.errors import PermissionDenied
from xianchangtong.domain.models import Actor, Event, EventSession


def ensure_event_manager(actor: Actor, event: Event) -> None:
    """要求操作者能维护该活动。活动负责人天然拥有维护权。"""
    if (
        actor.is_platform_admin
        or event.organizer_id == actor.account_id
        or actor.can_manage_event(event.id)
    ):
        return
    raise PermissionDenied("没有该活动的维护权限")


def ensure_event_owner(actor: Actor, event: Event) -> None:
    """要求操作者是活动负责人或平台管理员。"""
    if actor.is_platform_admin or event.organizer_id == actor.account_id:
        return
    raise PermissionDenied("只有活动负责人可以执行该操作")


def ensure_reviewer(actor: Actor, organizer_id: int) -> None:
    """要求操作者是平台管理员且不是该活动的组织者。"""
    if not actor.is_platform_admin:
        raise PermissionDenied("需要平台管理员权限")
    if organizer_id == actor.account_id:
        raise PermissionDenied("不能审核自己负责的活动")


def ensure_scanner(actor: Actor, session: EventSession) -> None:
    """要求操作者拥有该场次的检票授权。"""
    if actor.can_scan_session(session.id):
        return
    raise PermissionDenied("没有该场次的检票权限")


def ensure_admin(actor: Actor) -> None:
    """要求平台管理员权限。"""
    if actor.is_platform_admin:
        return
    raise PermissionDenied("需要平台管理员权限")
