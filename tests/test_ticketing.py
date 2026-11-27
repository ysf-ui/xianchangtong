"""电子票与在线验票的测试。"""

from __future__ import annotations

import unittest
from datetime import datetime

from tests.support import Scenario
from xianchangtong.domain.enums import EnrollmentStatus, Role
from xianchangtong.domain.errors import PermissionDenied, StateConflict


class TicketingTest(unittest.TestCase):
    """验票窗口、重复扫描与失败分支。"""

    def setUp(self) -> None:
        self.scenario = Scenario()
        self.app = self.scenario.app
        self.clock = self.scenario.clock
        self.alice = self.scenario.actor("alice")
        self.enrollment = self.scenario.enroll("alice")
        self.code = str(self.enrollment["ticket_code"])

    def tearDown(self) -> None:
        self.scenario.close()

    def _gate(self):
        """取带检票授权的检票员。"""
        return self.scenario.actor("gate01")

    def test_checkin_accepts_and_keeps_first_time(self) -> None:
        """首次验票成功，重复扫描返回同一时间。"""
        self.clock.set(datetime(2026, 12, 1, 13, 45))
        first = self.app.ticketing.check_in(
            self._gate(), self.scenario.session_id, self.code
        )
        self.assertEqual(first["kind"], "ACCEPTED")
        self.clock.advance(minutes=5)
        again = self.app.ticketing.check_in(
            self._gate(), self.scenario.session_id, self.code
        )
        self.assertEqual(again["kind"], "REPEATED")
        self.assertEqual(again["checked_in_at"], first["checked_in_at"])
        rows = self.app.booking.list_mine(self.alice)
        self.assertEqual(rows[0]["status"], "CHECKED_IN")

    def test_checkin_rejected_before_window(self) -> None:
        """开场前 30 分钟之前不开始验票。"""
        self.clock.set(datetime(2026, 12, 1, 13, 0))
        with self.assertRaises(StateConflict):
            self.app.ticketing.check_in(
                self._gate(), self.scenario.session_id, self.code
            )

    def test_checkin_rejected_after_session(self) -> None:
        """场次结束后停止验票。"""
        self.clock.set(datetime(2026, 12, 1, 16, 30))
        with self.assertRaises(StateConflict):
            self.app.ticketing.check_in(
                self._gate(), self.scenario.session_id, self.code
            )

    def test_cross_session_ticket_is_rejected(self) -> None:
        """票码不能跨场次使用。"""
        gate_account = self.scenario._account_id("gate01")
        self.app.auth.grant(
            self.scenario.admin,
            gate_account,
            Role.GATE,
            session_id=self.scenario.online_session_id,
        )
        self.clock.set(datetime(2026, 12, 2, 19, 0))
        result = self.app.ticketing.check_in(
            self.scenario.actor("gate01"),
            self.scenario.online_session_id,
            self.code,
        )
        self.assertEqual(result["kind"], "REJECTED")
        self.assertIn("不属于本场次", result["message"])

    def test_void_ticket_is_rejected(self) -> None:
        """撤回后票码失效，验票直接拒绝。"""
        self.app.booking.withdraw(
            self.alice,
            int(self.enrollment["enrollment_id"]),
            "来不了",
            "req-withdraw-checkin",
        )
        self.clock.set(datetime(2026, 12, 1, 13, 45))
        result = self.app.ticketing.check_in(
            self._gate(), self.scenario.session_id, self.code
        )
        self.assertEqual(result["kind"], "REJECTED")
        self.assertIn("失效", result["message"])

    def test_admin_without_gate_grant_is_denied(self) -> None:
        """平台管理员本身不带验票权限。"""
        self.clock.set(datetime(2026, 12, 1, 13, 45))
        with self.assertRaises(PermissionDenied):
            self.app.ticketing.check_in(
                self.scenario.admin, self.scenario.session_id, self.code
            )
        rows = self.app.db.query(
            "SELECT * FROM audits WHERE action = 'CHECKIN' AND result = 'DENIED'"
        )
        self.assertEqual(len(rows), 1)

    def test_unknown_code_is_rejected_and_audited(self) -> None:
        """票码不存在时返回拒绝并记失败审计。"""
        self.clock.set(datetime(2026, 12, 1, 13, 45))
        result = self.app.ticketing.check_in(
            self._gate(), self.scenario.session_id, "OCTM-0000-0000-0000"
        )
        self.assertEqual(result["kind"], "REJECTED")
        rows = self.app.db.query(
            "SELECT * FROM audits WHERE action = 'CHECKIN' AND result = 'FAILED'"
        )
        self.assertEqual(len(rows), 1)

    def test_checkin_marks_enrollment_and_summary(self) -> None:
        """验票后统计数字同步更新。"""
        self.clock.set(datetime(2026, 12, 1, 13, 45))
        self.app.ticketing.check_in(self._gate(), self.scenario.session_id, self.code)
        summary = self.app.ticketing.session_gate_summary(self.scenario.session_id)
        self.assertEqual(summary["checked_in"], 1)
        self.assertEqual(summary["confirmed"], 0)
        enrollment = self.app.db.query_one(
            "SELECT status FROM enrollments WHERE id = ?",
            (self.enrollment["enrollment_id"],),
        )
        self.assertEqual(enrollment["status"], EnrollmentStatus.CHECKED_IN.value)


if __name__ == "__main__":
    unittest.main()
