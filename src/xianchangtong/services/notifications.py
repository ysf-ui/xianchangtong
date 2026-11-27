"""站内通知查询。

通知由后台任务投递，写入时带 ``dedup_key``，同一件事对同一个人只会留下
一条可见记录。消息本身不存票的状态，入口是否可用由报名当前状态决定。
"""

from __future__ import annotations

from xianchangtong.domain.clock import Clock
from xianchangtong.domain.models import Actor
from xianchangtong.infra.database import Database
from xianchangtong.infra.repositories import NoticeRepository


class NoticeService:
    """参与者消息中心。"""

    def __init__(self, db: Database, clock: Clock) -> None:
        self.db = db
        self.clock = clock
        self.notices = NoticeRepository(db)

    def list_mine(self, actor: Actor) -> list[dict[str, object]]:
        """按时间倒序返回本人的通知。"""
        return self.notices.list_for(actor.account_id)

    def unread_count(self, actor: Actor) -> int:
        """未读数量，界面用作角标。"""
        return self.notices.count_unread(actor.account_id)

    def mark_read(self, actor: Actor, notice_id: int) -> None:
        """标记已读。"""
        with self.db.transaction():
            self.notices.mark_read(notice_id, actor.account_id, self.clock.now())
