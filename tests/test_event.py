"""活动草稿、审核发布、修订与检索的测试。"""

from __future__ import annotations

import unittest
from datetime import timedelta

from tests.support import Scenario
from xianchangtong.domain.enums import EventStatus, ReviewStatus
from xianchangtong.domain.errors import StateConflict, ValidationError


class EventTest(unittest.TestCase):
    """活动状态流转。"""

    def setUp(self) -> None:
        self.scenario = Scenario()
        self.app = self.scenario.app
        self.clock = self.scenario.clock

    def tearDown(self) -> None:
        self.scenario.close()

    def _new_draft(self, title: str = "新活动草稿") -> int:
        event = self.app.events.create_draft(
            self.scenario.org, title, "简介", "讲座", "北京"
        )
        return event.id

    def _add_ready_session(self, event_id: int, capacity: int = 10) -> int:
        session = self.app.events.add_session(
            self.scenario.org,
            event_id,
            venue="A101",
            capacity=capacity,
            open_at=self.clock.now(),
            deadline=self.clock.now() + timedelta(days=5),
            starts_at=self.clock.now() + timedelta(days=6),
            ends_at=self.clock.now() + timedelta(days=6, hours=2),
        )
        return session.id

    def test_submit_requires_session(self) -> None:
        """没有场次时不能提交审核。"""
        event_id = self._new_draft()
        with self.assertRaises(ValidationError) as ctx:
            self.app.events.submit_review(self.scenario.org, event_id)
        self.assertIn("至少需要一个场次", str(ctx.exception))

    def test_submit_requires_tier(self) -> None:
        """场次没有票种时不能提交。"""
        event_id = self._new_draft()
        self._add_ready_session(event_id)
        with self.assertRaises(ValidationError) as ctx:
            self.app.events.submit_review(self.scenario.org, event_id)
        self.assertIn("至少需要一个票种", str(ctx.exception))

    def test_tier_quota_cannot_exceed_capacity(self) -> None:
        """票种配额之和不能超过场次容量。"""
        event_id = self._new_draft()
        session_id = self._add_ready_session(event_id, capacity=2)
        with self.assertRaises(ValidationError):
            self.app.events.add_tier(
                self.scenario.org, event_id, session_id, "超售票", 3
            )

    def test_session_time_order_is_validated(self) -> None:
        """报名截止不能晚于开场。"""
        event_id = self._new_draft()
        with self.assertRaises(ValidationError):
            self.app.events.add_session(
                self.scenario.org,
                event_id,
                venue="A101",
                capacity=10,
                open_at=self.clock.now(),
                deadline=self.clock.now() + timedelta(days=8),
                starts_at=self.clock.now() + timedelta(days=6),
                ends_at=self.clock.now() + timedelta(days=6, hours=2),
            )

    def test_reject_requires_reason(self) -> None:
        """驳回必须填写原因。"""
        event_id = self._new_draft()
        session_id = self._add_ready_session(event_id)
        self.app.events.add_tier(self.scenario.org, event_id, session_id, "免费票", 10)
        self.app.events.submit_review(self.scenario.org, event_id)
        pending = self.app.events.pending_reviews(self.scenario.admin)
        revision_id = int(
            [item for item in pending if item["event_id"] == event_id][0]["id"]
        )
        with self.assertRaises(ValidationError):
            self.app.events.review_revision(
                self.scenario.admin, revision_id, approve=False
            )

    def test_reject_returns_to_draft_and_next_edit_creates_version(self) -> None:
        """驳回后退回草稿，再次编辑会生成新版本。"""
        event_id = self._new_draft()
        session_id = self._add_ready_session(event_id)
        self.app.events.add_tier(self.scenario.org, event_id, session_id, "免费票", 10)
        self.app.events.submit_review(self.scenario.org, event_id)
        pending = self.app.events.pending_reviews(self.scenario.admin)
        revision_id = int(
            [item for item in pending if item["event_id"] == event_id][0]["id"]
        )
        self.app.events.review_revision(
            self.scenario.admin, revision_id, approve=False, reason="时间写错了"
        )
        event = self.app.db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
        self.assertEqual(event["status"], EventStatus.DRAFT.value)
        revision = self.app.events.revision_view(revision_id)
        self.assertIs(revision.review_status, ReviewStatus.REJECTED)
        updated = self.app.events.update_content(
            self.scenario.org, event_id, "改好的标题", "新简介", "讲座", "北京"
        )
        self.assertEqual(updated.version, 2)
        self.assertIs(updated.review_status, ReviewStatus.DRAFT)

    def test_publish_locks_sessions_and_content(self) -> None:
        """发布后时间地点配额锁定，内容只能走简介修订。"""
        with self.assertRaises(StateConflict):
            self.app.events.add_session(
                self.scenario.org,
                self.scenario.event_id,
                venue="新场地",
                capacity=5,
                open_at=self.clock.now(),
                deadline=self.clock.now() + timedelta(days=1),
                starts_at=self.clock.now() + timedelta(days=2),
                ends_at=self.clock.now() + timedelta(days=2, hours=1),
            )
        with self.assertRaises(StateConflict):
            self.app.events.update_content(
                self.scenario.org,
                self.scenario.event_id,
                "直接改标题",
                "直接改简介",
                "工作坊",
                "北京",
            )

    def test_public_summary_revision_keeps_old_until_approved(self) -> None:
        """简介修订在通过前继续展示原公开版本。"""
        before = self.app.events.detail(self.scenario.event_id)
        old_title = before["public_revision"].title
        revision = self.app.events.propose_revision(
            self.scenario.org, self.scenario.event_id, "修订后的标题", "修订后的简介"
        )
        during = self.app.events.detail(self.scenario.event_id)
        self.assertEqual(during["public_revision"].title, old_title)
        pending = self.app.events.pending_reviews(self.scenario.admin)
        target = [item for item in pending if item["id"] == revision.id][0]
        self.app.events.review_revision(
            self.scenario.admin, int(target["id"]), approve=True
        )
        after = self.app.events.detail(self.scenario.event_id)
        self.assertEqual(after["public_revision"].title, "修订后的标题")
        self.assertEqual(after["event"].status, EventStatus.PUBLISHED)

    def test_rejected_revision_keeps_public_summary(self) -> None:
        """简介修订被驳回时保留原简介。"""
        before = self.app.events.detail(self.scenario.event_id)
        old_title = before["public_revision"].title
        revision = self.app.events.propose_revision(
            self.scenario.org, self.scenario.event_id, "会被驳回的标题", "简介"
        )
        self.app.events.review_revision(
            self.scenario.admin, revision.id, approve=False, reason="表述不清"
        )
        after = self.app.events.detail(self.scenario.event_id)
        self.assertEqual(after["public_revision"].title, old_title)

    def test_cancel_event_marks_enrollments_and_tickets(self) -> None:
        """未开场活动可以整场取消，报名与票码一起失效。"""
        outcome = self.scenario.enroll("alice")
        affected = self.app.events.cancel_event(
            self.scenario.org, self.scenario.event_id, "场地临时关闭"
        )
        self.assertEqual(affected, 1)
        rows = self.app.booking.list_mine(self.scenario.actor("alice"))
        self.assertEqual(rows[0]["status"], "CANCELED")
        ticket = self.app.db.query_one(
            "SELECT status FROM tickets WHERE enrollment_id = ?",
            (outcome["enrollment_id"],),
        )
        self.assertEqual(ticket["status"], "VOID")
        self.app.scheduler.run_until_idle()
        notices = self.app.notices.list_mine(self.scenario.actor("alice"))
        self.assertEqual([item["kind"] for item in notices], ["CANCELED"])

    def test_cancel_denied_after_session_started(self) -> None:
        """有场次开场后不能整场取消。"""
        self.clock.set(self.clock.now() + timedelta(days=11, hours=5))
        with self.assertRaises(StateConflict):
            self.app.events.cancel_event(
                self.scenario.org, self.scenario.event_id, "来晚了"
            )

    def test_search_returns_event_once_and_stably(self) -> None:
        """同一活动多个场次命中时只出现一次。"""
        result = self.app.events.search(self.scenario.org, keyword="手作")
        self.assertEqual(result["total"], 1)
        self.assertEqual(len(result["items"]), 1)
        first = result["items"][0]
        self.assertEqual(first["code"], "EVT-001")

    def test_search_filters_by_category_city_and_date(self) -> None:
        """分类、城市、日期区间都能组合筛选。"""
        matched = self.app.events.search(
            self.scenario.org,
            category="工作坊",
            city="北京",
            date_from="2026-12-01",
            date_to="2026-12-01",
        )
        self.assertEqual(matched["total"], 1)
        missing = self.app.events.search(self.scenario.org, city="上海")
        self.assertEqual(missing["total"], 0)
        reversed_range = self.assertRaises(ValidationError)
        with reversed_range:
            self.app.events.search(
                self.scenario.org, date_from="2026-12-05", date_to="2026-12-01"
            )

    def test_search_date_and_availability_share_session(self) -> None:
        """日期与可用性必须落在同一个场次。"""
        result = self.app.events.search(
            self.scenario.org,
            date_from="2026-12-03",
            date_to="2026-12-03",
            available_only=True,
        )
        self.assertEqual(result["total"], 0)

    def test_session_card_state_changes_with_time(self) -> None:
        """场次状态随报名窗口与余量变化。"""
        detail = self.app.events.detail(self.scenario.event_id)
        self.assertEqual(detail["sessions"][0]["state"], "可报名")
        self.clock.set(self.clock.now() + timedelta(days=11))
        expired = self.app.events.detail(self.scenario.event_id)
        self.assertEqual(expired["sessions"][0]["state"], "已截止")


if __name__ == "__main__":
    unittest.main()
