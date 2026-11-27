"""报名、候补、撤回与递补的测试。"""

from __future__ import annotations

import unittest
from datetime import timedelta

from tests.support import Scenario
from xianchangtong.domain.errors import (
    CapacityExceeded,
    DeadlinePassed,
    IdempotencyConflict,
    PermissionDenied,
    StateConflict,
)


class BookingTest(unittest.TestCase):
    """报名主流程。"""

    def setUp(self) -> None:
        self.scenario = Scenario()
        self.app = self.scenario.app
        self.clock = self.scenario.clock

    def tearDown(self) -> None:
        self.scenario.close()

    def test_confirm_issues_ticket(self) -> None:
        """有余量时立即确认并签发电子票。"""
        result = self.scenario.enroll("alice", request_id="req-alice")
        self.assertEqual(result["kind"], "CONFIRMED")
        self.assertTrue(result["ticket_code"].startswith("OCTM-"))
        rows = self.app.booking.list_mine(self.scenario.actor("alice"))
        self.assertEqual(rows[0]["status"], "CONFIRMED")
        self.assertTrue(rows[0]["ticket_visible"])

    def test_full_without_waitlist_is_rejected(self) -> None:
        """满额时用户没有选择候补就直接拒绝，不自动塞进队列。"""
        self.scenario.enroll("alice")
        self.scenario.enroll("bob")
        with self.assertRaises(CapacityExceeded):
            self.scenario.enroll("carol")
        waitlisted = self.app.db.query_one(
            "SELECT COUNT(*) AS total FROM enrollments WHERE status = 'WAITLISTED'"
        )
        self.assertEqual(waitlisted["total"], 0)

    def test_full_with_waitlist_gets_queue_number(self) -> None:
        """明确选择候补后按队号排队。"""
        self.scenario.enroll("alice")
        self.scenario.enroll("bob")
        result = self.scenario.enroll("carol", allow_waitlist=True)
        self.assertEqual(result["kind"], "WAITLISTED")
        self.assertEqual(result["queue_number"], 1)
        self.assertEqual(result["position"], 1)

    def test_second_active_enrollment_conflicts(self) -> None:
        """同一场次无论票种都只能有一条有效报名。"""
        self.scenario.enroll("alice")
        with self.assertRaises(StateConflict):
            self.scenario.enroll("alice", tier_name="学生票")

    def test_withdraw_releases_and_promotes_head(self) -> None:
        """撤回释放名额，后台任务把队首递补为已确认。"""
        alice = self.scenario.enroll("alice", request_id="req-alice")
        self.scenario.enroll("bob", request_id="req-bob")
        self.scenario.enroll("carol", request_id="req-carol", allow_waitlist=True)
        withdrawn = self.app.booking.withdraw(
            self.scenario.actor("alice"),
            int(alice["enrollment_id"]),
            "临时有事",
            "req-withdraw",
        )
        self.assertTrue(withdrawn["released"])
        self.app.scheduler.run_until_idle()
        carol = self.app.booking.list_mine(self.scenario.actor("carol"))[0]
        self.assertEqual(carol["status"], "CONFIRMED")
        self.assertTrue(carol["ticket_visible"])
        notices = self.app.notices.list_mine(self.scenario.actor("carol"))
        self.assertEqual(notices[0]["kind"], "PROMOTED")

    def test_withdraw_after_deadline_is_rejected(self) -> None:
        """截止之后不能撤回。"""
        alice = self.scenario.enroll("alice")
        self.clock.advance(days=10, hours=12)
        with self.assertRaises(DeadlinePassed):
            self.app.booking.withdraw(
                self.scenario.actor("alice"),
                int(alice["enrollment_id"]),
                "来不及了",
                "req-late",
            )

    def test_withdraw_other_user_is_denied(self) -> None:
        """只能撤回自己的报名。"""
        alice = self.scenario.enroll("alice")
        with self.assertRaises(PermissionDenied):
            self.app.booking.withdraw(
                self.scenario.actor("bob"),
                int(alice["enrollment_id"]),
                "不是我的",
                "req-wrong-owner",
            )

    def test_idempotent_replay_returns_same_result(self) -> None:
        """同标识同参数重放返回第一次的结果。"""
        first = self.scenario.enroll("alice", request_id="req-same")
        again = self.scenario.enroll("alice", request_id="req-same")
        self.assertEqual(first, again)
        count = self.app.db.scalar("SELECT COUNT(*) FROM enrollments")
        self.assertEqual(count, 1)

    def test_idempotency_conflict_detects_different_payload(self) -> None:
        """同标识换参数被拒绝。"""
        self.scenario.enroll("alice", tier_name="标准票", request_id="req-conflict")
        with self.assertRaises(IdempotencyConflict):
            self.scenario.enroll("alice", tier_name="学生票", request_id="req-conflict")

    def test_waitlist_expires_at_deadline(self) -> None:
        """截止后候补统一转为已撤回。"""
        self.scenario.enroll("alice")
        self.scenario.enroll("bob")
        self.scenario.enroll("carol", allow_waitlist=True)
        self.clock.advance(days=10, hours=12)
        self.app.scheduler.run_until_idle()
        carol = self.app.booking.list_mine(self.scenario.actor("carol"))[0]
        self.assertEqual(carol["status"], "WITHDRAWN")
        self.assertIn("截止", carol["withdrawal_reason"])

    def test_confirmed_marked_absent_after_session(self) -> None:
        """场次结束后未验票的已确认报名标记缺席。"""
        self.scenario.enroll("alice")
        self.scenario.enroll("bob")
        self.clock.set(self.clock.now() + timedelta(days=11, hours=7, minutes=30))
        self.app.scheduler.run_until_idle()
        for nickname in ("alice", "bob"):
            rows = self.app.booking.list_mine(self.scenario.actor(nickname))
            self.assertEqual(rows[0]["status"], "ABSENT")

    def test_ticket_hidden_after_withdraw(self) -> None:
        """撤回后不再显示可用票码。"""
        alice = self.scenario.enroll("alice")
        self.app.booking.withdraw(
            self.scenario.actor("alice"),
            int(alice["enrollment_id"]),
            "改主意了",
            "req-withdraw-2",
        )
        rows = self.app.booking.list_mine(self.scenario.actor("alice"))
        self.assertFalse(rows[0]["ticket_visible"])
        self.assertIn("失效", rows[0]["hint"])


if __name__ == "__main__":
    unittest.main()
