"""审计服务。

审计写入是业务事务的一部分：调用方在同一个事务里写业务状态和审计，成功
一起提交、失败一起回滚。鉴权失败这类“还没进业务事务”的尝试由
:meth:`AuditService.record_now` 单独落库，否则越权行为会完全不留痕迹。
"""

from __future__ import annotations

from datetime import datetime

from xianchangtong.domain.clock import Clock
from xianchangtong.domain.enums import AuditResult
from xianchangtong.domain.errors import PermissionDenied
from xianchangtong.domain.models import Actor
from xianchangtong.infra.database import Database
from xianchangtong.infra.repositories import AuditRepository, EventRepository


class AuditService:
    """写入与检索关键操作记录。"""

    def __init__(self, db: Database, clock: Clock) -> None:
        self.db = db
        self.clock = clock
        self.repo = AuditRepository(db)
        self.events = EventRepository(db)

    def write(
        self,
        actor_id: int | None,
        action: str,
        target_type: str,
        target_id: int | None,
        result: AuditResult,
        reason: str | None = None,
        state_change: str | None = None,
        event_id: int | None = None,
        request_id: str | None = None,
        moment: datetime | None = None,
    ) -> None:
        """在调用方的事务里写一条审计。"""
        self.repo.create(
            actor_id=actor_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            event_id=event_id,
            request_id=request_id,
            result=result,
            reason=reason,
            state_change=state_change,
            now=moment or self.clock.now(),
        )

    def record_now(
        self,
        actor_id: int | None,
        action: str,
        target_type: str,
        target_id: int | None,
        result: AuditResult,
        reason: str | None = None,
        state_change: str | None = None,
        event_id: int | None = None,
        request_id: str | None = None,
    ) -> None:
        """单独开事务写审计，用于鉴权失败等场景。"""
        with self.db.transaction():
            self.write(
                actor_id=actor_id,
                action=action,
                target_type=target_type,
                target_id=target_id,
                result=result,
                reason=reason,
                state_change=state_change,
                event_id=event_id,
                request_id=request_id,
            )

    def query(
        self,
        actor: Actor,
        *,
        event_id: int | None = None,
        actor_id: int | None = None,
        action: str = "",
        result: str = "",
        date_from: str = "",
        date_to: str = "",
        request_id: str = "",
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, object]:
        """按条件检索审计。

        平台管理员能看全平台；组织者只能看自己负责活动范围内的事件；其他
        角色没有审计查询入口。
        """
        if actor.is_platform_admin:
            scope: list[int] | None = None
        else:
            owned = [
                event.id for event in self.events.list_by_organizer(actor.account_id)
            ]
            scope = sorted(set(owned) | actor.organize_event_ids())
            if not scope:
                raise PermissionDenied("只有管理员或组织者可以检索审计")
        safe_page = max(1, page)
        offset = (safe_page - 1) * page_size
        items = self.repo.query(
            scope,
            event_id,
            actor_id,
            action,
            result,
            date_from,
            date_to,
            request_id,
            page_size,
            offset,
        )
        total = self.repo.count(
            scope,
            event_id,
            actor_id,
            action,
            result,
            date_from,
            date_to,
            request_id,
        )
        return {
            "items": items,
            "total": total,
            "page": safe_page,
            "page_size": page_size,
        }

    def actions(self) -> list[str]:
        """返回出现过的动作名，供筛选下拉框使用。"""
        rows = self.db.query("SELECT DISTINCT action FROM audits ORDER BY action")
        return [str(row["action"]) for row in rows]
