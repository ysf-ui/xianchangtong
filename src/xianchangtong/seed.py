"""演示数据。

界面第一次启动时会写入一组贴近真实的样例数据：两个已发布活动（含多个
场次与票种）、一个待审核活动、若干报名与一条候补，以及对应的角色授权。
所有时间都相对当前时间生成，打开界面就能直接操作。
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

from xianchangtong.application import Application
from xianchangtong.domain.enums import Role

DEMO_PASSWORD = "pass1234"
ADMIN_PASSWORD = "admin123"
ORG_PASSWORD = "org12345"
GATE_PASSWORD = "gate1234"


def _at(base: datetime, days: int, hour: int, minute: int = 0) -> datetime:
    """返回相对基准日的某个时刻。"""
    return datetime.combine((base + timedelta(days=days)).date(), time(hour, minute))


def _account_id(app: Application, nickname: str) -> int:
    """按昵称取账号主键。"""
    return int(app.db.scalar("SELECT id FROM accounts WHERE nickname = ?", (nickname,)))


def _approve_and_publish(app: Application, admin, org, event_id: int) -> None:
    """把草稿送审、审核通过并发布。"""
    app.events.submit_review(org, event_id)
    pending = [
        item
        for item in app.events.pending_reviews(admin)
        if item["event_id"] == event_id
    ]
    if not pending:
        raise RuntimeError("演示数据：审核队列里没有刚提交的活动")
    app.events.review_revision(admin, int(pending[0]["id"]), approve=True)
    app.events.publish(org, event_id)


def seed_database(app: Application) -> None:
    """写入演示数据，已有账号时直接返回。"""
    if int(app.db.scalar("SELECT COUNT(*) FROM accounts") or 0) > 0:
        return
    for nickname in ("alice", "bob", "carol", "dave"):
        app.auth.register(nickname, DEMO_PASSWORD)
    app.auth.register("org001", ORG_PASSWORD)
    app.auth.register("gate01", GATE_PASSWORD)
    app.auth.register("admin", ADMIN_PASSWORD)

    app.bootstrap_admin("admin")
    admin_token, _ = app.login("admin", ADMIN_PASSWORD)
    admin = app.auth.resolve(admin_token)
    _, org = app.login("org001", ORG_PASSWORD)
    now = app.clock.now()

    event = app.events.create_draft(
        org,
        title="2026 春季校园开放日 · 主会场",
        description=(
            "校园开放日主会场活动，包含实验室参观、社团展示与两场主题分享。"
            "报名成功后凭电子票在开场前 30 分钟入场。"
        ),
        category="开放日",
        city="北京",
    )
    main = app.events.add_session(
        org,
        event.id,
        venue="主会场 · 大学生活动中心",
        capacity=30,
        open_at=now - timedelta(days=1),
        deadline=_at(now, 2, 20, 0),
        starts_at=_at(now, 3, 14, 0),
        ends_at=_at(now, 3, 16, 0),
    )
    app.events.add_tier(org, event.id, main.id, "标准票", 18)
    app.events.add_tier(org, event.id, main.id, "学生票", 10)
    lab = app.events.add_session(
        org,
        event.id,
        venue="分场 · 创新实验室",
        capacity=12,
        open_at=now - timedelta(days=1),
        deadline=_at(now, 3, 12, 0),
        starts_at=_at(now, 3, 18, 0),
        ends_at=_at(now, 3, 19, 30),
    )
    app.events.add_tier(org, event.id, lab.id, "参观票", 12)
    _approve_and_publish(app, admin, org, event.id)
    app.auth.grant(
        admin,
        _account_id(app, "gate01"),
        Role.GATE,
        session_id=main.id,
    )

    _, alice = app.login("alice", DEMO_PASSWORD)
    _, bob = app.login("bob", DEMO_PASSWORD)
    _, carol = app.login("carol", DEMO_PASSWORD)
    detail = app.events.detail(event.id)
    standard = int(detail["sessions"][0]["tiers"][0]["id"])
    lab_tier = int(detail["sessions"][1]["tiers"][0]["id"])
    app.booking.enroll(alice, main.id, standard, "seed-alice-1")
    app.booking.enroll(bob, main.id, standard, "seed-bob-1")
    app.booking.enroll(carol, main.id, standard, "seed-carol-1")
    app.booking.enroll(alice, lab.id, lab_tier, "seed-alice-2")

    walk_event = app.events.create_draft(
        org,
        title="城市漫步 · 老城路线",
        description="沿老城胡同步行三公里，讲解街区变迁，集合点报名后通知。",
        category="城市漫步",
        city="北京",
    )
    walk = app.events.add_session(
        org,
        walk_event.id,
        venue="集合点 · 鼓楼地铁站 A 口",
        capacity=20,
        open_at=now,
        deadline=_at(now, 5, 18, 0),
        starts_at=_at(now, 6, 9, 0),
        ends_at=_at(now, 6, 12, 0),
    )
    app.events.add_tier(org, walk_event.id, walk.id, "免费票", 20)
    app.events.submit_review(org, walk_event.id)

    reading_event = app.events.create_draft(
        org,
        title="城市读书会 · 冬季共读",
        description="共读一本书，现场交换笔记。名额有限，先到先得。",
        category="读书会",
        city="北京",
    )
    reading = app.events.add_session(
        org,
        reading_event.id,
        venue="社区图书馆 · 二层",
        capacity=2,
        open_at=now - timedelta(days=2),
        deadline=_at(now, 1, 20, 0),
        starts_at=_at(now, 2, 19, 0),
        ends_at=_at(now, 2, 21, 0),
    )
    app.events.add_tier(org, reading_event.id, reading.id, "免费票", 2)
    _approve_and_publish(app, admin, org, reading_event.id)
    reading_detail = app.events.detail(reading_event.id)
    reading_tier = int(reading_detail["sessions"][0]["tiers"][0]["id"])
    app.booking.enroll(alice, reading.id, reading_tier, "seed-reading-alice")
    app.booking.enroll(bob, reading.id, reading_tier, "seed-reading-bob")
    _, dave = app.login("dave", DEMO_PASSWORD)
    app.booking.enroll(
        dave, reading.id, reading_tier, "seed-reading-dave", allow_waitlist=True
    )
    app.scheduler.run_until_idle()
