"""审计检索与失败尝试留痕的测试。"""

from __future__ import annotations

import unittest

from tests.support import Scenario
from xianchangtong.domain.errors import PermissionDenied


class AuditTest(unittest.TestCase):
    """审计写入与按范围检索。"""

    def setUp(self) -> None:
        self.scenario = Scenario()
        self.app = self.scenario.app

    def tearDown(self) -> None:
        self.scenario.close()

    def test_failed_withdraw_leaves_denied_record(self) -> None:
        """越权撤回留下拒绝审计。"""
        enrollment = self.scenario.enroll("alice")
        with self.assertRaises(PermissionDenied):
            self.app.booking.withdraw(
                self.scenario.actor("bob"),
                int(enrollment["enrollment_id"]),
                "不是我的",
                "req-audit-denied",
            )
        rows = self.app.db.query(
            "SELECT * FROM audits "
            "WHERE action = 'ENROLL_WITHDRAW' AND result = 'DENIED'"
        )
        self.assertEqual(len(rows), 1)
        self.assertIn("他人", rows[0]["reason"])

    def test_request_id_traces_business_records(self) -> None:
        """同一请求标识可以追溯业务与审计。"""
        self.scenario.enroll("alice", request_id="trace-enroll-1")
        rows = self.app.audit.query(self.scenario.admin, request_id="trace-enroll-1")
        self.assertEqual(rows["total"], 1)
        self.assertEqual(rows["items"][0]["action"], "ENROLL_CONFIRM")

    def test_participant_cannot_query_audit(self) -> None:
        """普通参与者没有审计查询入口。"""
        with self.assertRaises(PermissionDenied):
            self.app.audit.query(self.scenario.actor("alice"))

    def test_organizer_scope_limited_to_own_events(self) -> None:
        """组织者只能看到自己活动范围内的审计。"""
        other_token, _ = self.app.login("dave", "pass1234")
        dave = self.app.auth.resolve(other_token)
        other = self.app.events.create_draft(dave, "别人的活动", "简介", "讲座", "上海")
        self.app.events.update_content(
            dave, other.id, "别人的活动（改名）", "简介", "讲座", "上海"
        )
        own = self.app.audit.query(self.scenario.org, page_size=100)
        actions = {item["action"] for item in own["items"]}
        self.assertIn("EVENT_CREATE", actions)
        other_ids = {item["event_id"] for item in own["items"]}
        self.assertNotIn(other.id, other_ids)

    def test_admin_sees_all_events(self) -> None:
        """管理员能检索全平台记录。"""
        result = self.app.audit.query(
            self.scenario.admin, action="EVENT_CREATE", page_size=100
        )
        self.assertGreaterEqual(result["total"], 1)
        for item in result["items"]:
            self.assertEqual(item["action"], "EVENT_CREATE")

    def test_audit_is_read_only_in_service_layer(self) -> None:
        """服务层不提供审计修改接口。"""
        self.assertFalse(hasattr(self.app.audit, "update"))
        self.assertFalse(hasattr(self.app.audit, "delete"))

    def test_date_filter(self) -> None:
        """按日期区间检索。"""
        self.scenario.enroll("alice")
        today = self.scenario.clock.now().strftime("%Y-%m-%d")
        result = self.app.audit.query(
            self.scenario.admin, date_from=today, date_to=today
        )
        self.assertGreater(result["total"], 0)
        empty = self.app.audit.query(
            self.scenario.admin, date_from="2030-01-01", date_to="2030-01-02"
        )
        self.assertEqual(empty["total"], 0)


if __name__ == "__main__":
    unittest.main()
