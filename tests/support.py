"""测试夹具。

统一用固定时钟建一个“已发布、有两个场次”的活动，测试只覆盖自己关心的
差异，避免每个用例都重写一遍建活动的样板代码。
"""

from __future__ import annotations

from datetime import datetime

from xianchangtong.application import Application
from xianchangtong.domain.clock import FixedClock
from xianchangtong.domain.enums import Role
from xianchangtong.domain.models import Actor

START = datetime(2026, 11, 20, 9, 0)


class Scenario:
    """一个可直接断言的应用场景。"""

    def __init__(self) -> None:
        self.clock = FixedClock(START)
        self.app = Application(":memory:", self.clock)
        self._register_accounts()
        self.admin = self.actor("admin")
        self.org = self.actor("org001")
        self.event_id = self._build_event()
        self.gate = self.actor("gate01")
        self.session_id = self._main_session_id()
        self.tier_standard = self.tier_id("标准票")
        self.tier_student = self.tier_id("学生票")

    # ------------------------------------------------------------------
    # 基础数据
    # ------------------------------------------------------------------
    def _register_accounts(self) -> None:
        for nickname in ("alice", "bob", "carol", "dave"):
            self.app.auth.register(nickname, "pass1234")
        self.app.auth.register("org001", "org12345")
        self.app.auth.register("gate01", "gate1234")
        self.app.auth.register("admin", "admin123")
        self.app.bootstrap_admin("admin")

    def _build_event(self) -> int:
        event = self.app.events.create_draft(
            self.org,
            title="测试活动 · 手作工作坊",
            description="用于自动化测试的活动简介。",
            category="工作坊",
            city="北京",
        )
        main = self.app.events.add_session(
            self.org,
            event.id,
            venue="主会场 A101",
            capacity=3,
            open_at=datetime(2026, 11, 20, 9, 0),
            deadline=datetime(2026, 11, 30, 20, 0),
            starts_at=datetime(2026, 12, 1, 14, 0),
            ends_at=datetime(2026, 12, 1, 16, 0),
        )
        self.app.events.add_tier(self.org, event.id, main.id, "标准票", 2)
        self.app.events.add_tier(self.org, event.id, main.id, "学生票", 1)
        online = self.app.events.add_session(
            self.org,
            event.id,
            venue="线上直播",
            capacity=20,
            open_at=datetime(2026, 11, 20, 9, 0),
            deadline=datetime(2026, 12, 2, 12, 0),
            starts_at=datetime(2026, 12, 2, 19, 0),
            ends_at=datetime(2026, 12, 2, 20, 30),
        )
        self.app.events.add_tier(self.org, event.id, online.id, "线上票", 20)
        self._main_id = main.id
        self._online_id = online.id
        self.app.events.submit_review(self.org, event.id)
        pending = self.app.events.pending_reviews(self.admin)
        self.app.events.review_revision(self.admin, int(pending[0]["id"]), approve=True)
        self.app.events.publish(self.org, event.id)
        self.app.auth.grant(
            self.admin,
            self._account_id("gate01"),
            Role.GATE,
            session_id=main.id,
        )
        return event.id

    def _main_session_id(self) -> int:
        return self._main_id

    @property
    def online_session_id(self) -> int:
        """线上场次主键，用于跨场次与第二个场次的测试。"""
        return self._online_id

    def _account_id(self, nickname: str) -> int:
        return int(
            self.app.db.scalar(
                "SELECT id FROM accounts WHERE nickname = ?", (nickname,)
            )
        )

    # ------------------------------------------------------------------
    # 常用操作
    # ------------------------------------------------------------------
    def actor(self, nickname: str) -> Actor:
        """登录并返回操作者视图。"""
        passwords = {
            "admin": "admin123",
            "org001": "org12345",
            "gate01": "gate1234",
        }
        password = passwords.get(nickname, "pass1234")
        token, _ = self.app.login(nickname, password)
        return self.app.actor(token)

    def tier_id(self, name: str) -> int:
        """按票种名取主键。"""
        detail = self.app.events.detail(self.event_id)
        for session in detail["sessions"]:
            if session["id"] != self.session_id:
                continue
            for tier in session["tiers"]:
                if tier["name"] == name:
                    return int(tier["id"])
        raise AssertionError(f"没有票种 {name}")

    def enroll(
        self,
        nickname: str,
        tier_name: str = "标准票",
        request_id: str | None = None,
        allow_waitlist: bool = False,
    ) -> dict[str, object]:
        """代某个参与者报名主会场。"""
        actor = self.actor(nickname)
        return self.app.booking.enroll(
            actor,
            self.session_id,
            self.tier_id(tier_name),
            request_id or f"req-{nickname}-{tier_name}",
            allow_waitlist=allow_waitlist,
        )

    def close(self) -> None:
        """关闭应用。"""
        self.app.close()
