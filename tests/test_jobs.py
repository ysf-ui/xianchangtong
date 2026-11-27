"""后台任务、重试与通知幂等的测试。"""

from __future__ import annotations

import unittest
from datetime import datetime

from tests.support import Scenario
from xianchangtong.domain.clock import to_iso
from xianchangtong.domain.enums import JobStatus, JobType, NoticeKind


class JobTest(unittest.TestCase):
    """持久任务的执行与重试。"""

    def setUp(self) -> None:
        self.scenario = Scenario()
        self.app = self.scenario.app
        self.clock = self.scenario.clock

    def tearDown(self) -> None:
        self.scenario.close()

    def test_notice_delivered_only_after_job_runs(self) -> None:
        """报名事务只写任务，通知由后台任务投递。"""
        self.scenario.enroll("alice")
        self.assertEqual(
            len(self.app.notices.list_mine(self.scenario.actor("alice"))), 0
        )
        self.app.scheduler.run_due()
        notices = self.app.notices.list_mine(self.scenario.actor("alice"))
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0]["kind"], NoticeKind.CONFIRMED.value)

    def test_notice_dedup_key_prevents_duplicates(self) -> None:
        """同一报名同一类型只保留一条通知。"""
        self.scenario.enroll("alice")
        self.app.scheduler.run_due()
        enrollment = self.app.db.query_one(
            "SELECT id, account_id, event_id, session_id FROM enrollments"
        )
        receiver = self.app.notices.notices
        first = receiver.create(
            kind=NoticeKind.CONFIRMED,
            recipient_id=int(enrollment["account_id"]),
            event_id=int(enrollment["event_id"]),
            session_id=int(enrollment["session_id"]),
            enrollment_id=int(enrollment["id"]),
            occurred_at=self.clock.now(),
            dedup_key=f"{enrollment['id']}:CONFIRMED",
        )
        self.assertFalse(first)
        total = self.app.db.scalar("SELECT COUNT(*) FROM notices")
        self.assertEqual(total, 1)

    def test_failed_job_retries_after_five_seconds(self) -> None:
        """任务失败按 5 秒退避重试，连续失败 5 次后标记失败。"""
        now = self.clock.now()
        self.app.db.execute(
            """
            INSERT INTO jobs(type, business_ref, event_id, status, attempts,
                             next_run_at, created_at, updated_at)
            VALUES (?, 999999, NULL, 'PENDING', 0, ?, ?, ?)
            """,
            (
                JobType.DELIVER_NOTICE.value,
                to_iso(now),
                to_iso(now),
                to_iso(now),
            ),
        )
        for round_no in range(1, 5):
            result = self.app.scheduler.run_due()
            self.assertEqual(result["retried"], 1)
            job = self.app.db.query_one("SELECT * FROM jobs ORDER BY id DESC LIMIT 1")
            self.assertEqual(job["attempts"], round_no)
            self.assertEqual(job["status"], JobStatus.PENDING.value)
            self.clock.advance(seconds=5)
        self.app.scheduler.run_due()
        job = self.app.db.query_one("SELECT * FROM jobs ORDER BY id DESC LIMIT 1")
        self.assertEqual(job["status"], JobStatus.FAILED.value)
        self.assertIn("报名不存在", job["last_error"])

    def test_cancel_event_stops_pending_jobs(self) -> None:
        """整场取消后，未执行的任务不再运行。"""
        self.scenario.enroll("alice")
        before = int(
            self.app.db.scalar("SELECT COUNT(*) FROM jobs WHERE status = 'PENDING'")
        )
        self.assertGreater(before, 0)
        self.app.events.cancel_event(
            self.scenario.org, self.scenario.event_id, "临时取消"
        )
        pending = int(
            self.app.db.scalar(
                """
                SELECT COUNT(*) FROM jobs
                WHERE status = 'PENDING' AND event_id = ? AND type != 'DELIVER_NOTICE'
                """,
                (self.scenario.event_id,),
            )
        )
        self.assertEqual(pending, 0)

    def test_promote_job_respects_canceled_event(self) -> None:
        """活动取消后，即使递补任务还没跑也不会重新确认。"""
        alice = self.scenario.enroll("alice")
        self.scenario.enroll("bob")
        self.scenario.enroll("carol", allow_waitlist=True)
        self.app.booking.withdraw(
            self.scenario.actor("alice"),
            int(alice["enrollment_id"]),
            "取消",
            "req-withdraw-cancel",
        )
        self.app.events.cancel_event(
            self.scenario.org, self.scenario.event_id, "场地问题"
        )
        self.app.scheduler.run_until_idle()
        rows = self.app.booking.list_mine(self.scenario.actor("carol"))
        self.assertEqual(rows[0]["status"], "CANCELED")

    def test_mark_absent_job_records_audit(self) -> None:
        """缺席标记由后台任务完成并写审计。"""
        self.scenario.enroll("alice")
        self.clock.set(datetime(2026, 12, 1, 16, 30))
        self.app.scheduler.run_until_idle()
        rows = self.app.db.query("SELECT * FROM audits WHERE action = 'MARK_ABSENT'")
        self.assertEqual(len(rows), 1)
        self.assertIn("缺席", rows[0]["state_change"])

    def test_worker_entry_count(self) -> None:
        """调度器能报告剩余任务数量。"""
        self.scenario.enroll("alice")
        self.assertGreater(self.app.scheduler.pending_count(), 0)
        self.clock.set(datetime(2026, 12, 2, 21, 0))
        self.app.scheduler.run_until_idle()
        self.assertEqual(self.app.scheduler.pending_count(), 0)


if __name__ == "__main__":
    unittest.main()
