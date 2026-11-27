"""统计与名单导出的测试。"""

from __future__ import annotations

import csv
import io
import unittest
from datetime import datetime

from tests.support import Scenario
from xianchangtong.domain.errors import PermissionDenied
from xianchangtong.services.reporting import CSV_COLUMNS, escape_cell


class ReportingTest(unittest.TestCase):
    """容量统计、到场率与 CSV 导出。"""

    def setUp(self) -> None:
        self.scenario = Scenario()
        self.app = self.scenario.app
        self.clock = self.scenario.clock

    def tearDown(self) -> None:
        self.scenario.close()

    def test_stats_before_session_end(self) -> None:
        """场次未结束时只统计报名状态，不计算到场率。"""
        self.scenario.enroll("alice")
        self.scenario.enroll("bob")
        self.scenario.enroll("carol", allow_waitlist=True)
        stats = self.app.reporting.session_stats(
            self.scenario.org, self.scenario.session_id
        )
        self.assertEqual(stats["capacity"], 3)
        self.assertEqual(stats["allocated"], 3)
        self.assertEqual(stats["unallocated"], 0)
        self.assertEqual(stats["confirmed"], 2)
        self.assertEqual(stats["waitlisted"], 1)
        self.assertEqual(stats["attendance_text"], "场次未结束")

    def test_attendance_uses_expected_attendees(self) -> None:
        """到场率以应到人数为分母，验票与缺席各占一半。"""
        alice = self.scenario.enroll("alice")
        self.scenario.enroll("bob")
        self.app.booking.withdraw(
            self.scenario.actor("alice"),
            int(alice["enrollment_id"]),
            "改期",
            "req-withdraw-report",
        )
        self.app.scheduler.run_until_idle()
        carol = self.scenario.enroll("carol")
        self.clock.set(datetime(2026, 12, 1, 13, 45))
        gate = self.scenario.actor("gate01")
        self.app.ticketing.check_in(
            gate, self.scenario.session_id, str(carol["ticket_code"])
        )
        self.clock.set(datetime(2026, 12, 1, 16, 30))
        self.app.scheduler.run_until_idle()
        stats = self.app.reporting.session_stats(
            self.scenario.org, self.scenario.session_id
        )
        self.assertEqual(stats["should_attend"], 2)
        self.assertEqual(stats["attendance_text"], "50%")

    def test_export_has_nine_columns_and_no_secret(self) -> None:
        """导出固定九列，不含票码和联系方式。"""
        self.scenario.enroll("alice")
        export = self.app.reporting.export_csv(
            self.scenario.org, self.scenario.session_id
        )
        text = str(export["text"])
        rows = list(csv.reader(io.StringIO(text)))
        self.assertEqual(tuple(rows[0]), CSV_COLUMNS)
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(rows[1]), 9)
        self.assertNotIn("OCTM-", text)
        self.assertTrue(bytes(export["content"]).startswith(b"\xef\xbb\xbf"))

    def test_escape_cell_blocks_formulas(self) -> None:
        """等号、加号、减号、@ 开头的单元格会被转义。"""
        for raw in ("=1+1", "+1", "-1", "@cmd", "\tcmd"):
            self.assertTrue(escape_cell(raw).startswith("'"))
        self.assertEqual(escape_cell("正常文本"), "正常文本")

    def test_stats_requires_event_permission(self) -> None:
        """普通参与者不能看统计。"""
        with self.assertRaises(PermissionDenied):
            self.app.reporting.session_stats(
                self.scenario.actor("alice"), self.scenario.session_id
            )

    def test_preview_limits_rows(self) -> None:
        """名单预览按限制条数返回。"""
        self.scenario.enroll("alice")
        self.scenario.enroll("bob")
        rows = self.app.reporting.preview(
            self.scenario.org, self.scenario.session_id, limit=1
        )
        self.assertEqual(len(rows), 1)

    def test_export_is_audited(self) -> None:
        """导出会留下审计记录，便于事后追溯。"""
        self.app.reporting.export_csv(self.scenario.org, self.scenario.session_id)
        rows = self.app.db.query("SELECT * FROM audits WHERE action = 'ENROLL_EXPORT'")
        self.assertEqual(len(rows), 1)
        self.assertIn("导出", rows[0]["state_change"])


if __name__ == "__main__":
    unittest.main()
