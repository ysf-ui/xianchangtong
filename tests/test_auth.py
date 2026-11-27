"""身份、会话与授权的测试。"""

from __future__ import annotations

import unittest
from datetime import timedelta

from tests.support import Scenario
from xianchangtong.domain.enums import Role
from xianchangtong.domain.errors import (
    AuthenticationError,
    PermissionDenied,
    StateConflict,
    ValidationError,
)


class AuthTest(unittest.TestCase):
    """注册、登录、退出与角色授权。"""

    def setUp(self) -> None:
        self.scenario = Scenario()
        self.app = self.scenario.app

    def tearDown(self) -> None:
        self.scenario.close()

    def test_register_then_login(self) -> None:
        """注册只创建参与者账号，登录后可解析出操作者。"""
        account = self.app.auth.register("newbie", "secret123")
        self.assertEqual(account.code, "U-0008")
        session = self.app.auth.login("newbie", "secret123")
        actor = self.app.auth.resolve(session.token)
        self.assertEqual(actor.account.nickname, "newbie")
        self.assertEqual(actor.organize_event_ids(), set())

    def test_wrong_password_is_rejected_and_audited(self) -> None:
        """密码错误不建立会话，并留下失败审计。"""
        with self.assertRaises(AuthenticationError):
            self.app.auth.login("alice", "wrong-password")
        rows = self.app.db.query(
            "SELECT * FROM audits WHERE action = 'SESSION_LOGIN' AND result = 'FAILED'"
        )
        self.assertEqual(len(rows), 1)
        self.assertIn("密码错误", rows[0]["reason"])

    def test_logout_revokes_session_immediately(self) -> None:
        """退出后原令牌立即失效。"""
        session = self.app.auth.login("alice", "pass1234")
        actor = self.app.auth.resolve(session.token)
        self.assertEqual(actor.account.nickname, "alice")
        self.app.auth.logout(session.token)
        with self.assertRaises(AuthenticationError):
            self.app.auth.resolve(session.token)

    def test_session_expires(self) -> None:
        """会话超过有效期后不能再使用。"""
        session = self.app.auth.login("alice", "pass1234")
        self.scenario.clock.advance(hours=13)
        with self.assertRaises(AuthenticationError):
            self.app.auth.resolve(session.token)

    def test_duplicate_nickname_rejected(self) -> None:
        """同名注册被拒绝。"""
        with self.assertRaises(StateConflict):
            self.app.auth.register("alice", "another123")

    def test_short_password_rejected(self) -> None:
        """口令长度不足时给出明确校验错误。"""
        with self.assertRaises(ValidationError):
            self.app.auth.register("shortpwd", "123")

    def test_non_admin_cannot_grant(self) -> None:
        """普通账号不能授权。"""
        with self.assertRaises(PermissionDenied):
            self.app.auth.grant(
                self.scenario.actor("alice"),
                self.scenario._account_id("bob"),
                Role.GATE,
                session_id=self.scenario.session_id,
            )

    def test_organizer_grant_is_scoped_to_event(self) -> None:
        """组织者授权只覆盖指定活动。"""
        dave = self.scenario._account_id("dave")
        self.app.auth.grant(self.scenario.admin, dave, Role.ORGANIZER, event_id=1)
        actor = self.scenario.actor("dave")
        self.assertTrue(actor.can_manage_event(1))
        self.assertFalse(actor.can_manage_event(2))

    def test_gate_grant_requires_session(self) -> None:
        """检票授权必须绑定场次。"""
        with self.assertRaises(ValidationError):
            self.app.auth.grant(
                self.scenario.admin,
                self.scenario._account_id("dave"),
                Role.GATE,
            )

    def test_bootstrap_admin_runs_once(self) -> None:
        """首个管理员只需要初始化一次。"""
        self.assertFalse(self.app.bootstrap_admin("admin"))

    def test_admin_cannot_review_own_event(self) -> None:
        """兼任组织者的管理员不能审核自己的活动。"""
        app = self.app
        org = self.scenario.org
        event = app.events.create_draft(org, "自审测试", "简介", "讲座", "北京")
        session = app.events.add_session(
            org,
            event.id,
            venue="A101",
            capacity=10,
            open_at=self.scenario.clock.now(),
            deadline=self.scenario.clock.now() + timedelta(days=1),
            starts_at=self.scenario.clock.now() + timedelta(days=2),
            ends_at=self.scenario.clock.now() + timedelta(days=2, hours=2),
        )
        app.events.add_tier(org, event.id, session.id, "免费票", 10)
        app.events.submit_review(org, event.id)
        admin = self.scenario.admin
        app.auth.grant(admin, self.scenario._account_id("org001"), Role.PLATFORM_ADMIN)
        org_admin = self.scenario.actor("org001")
        pending = app.events.pending_reviews(org_admin)
        target = [item for item in pending if item["event_id"] == event.id][0]
        self.assertFalse(target["can_review"])
        with self.assertRaises(PermissionDenied):
            app.events.review_revision(org_admin, int(target["id"]), approve=True)


if __name__ == "__main__":
    unittest.main()
