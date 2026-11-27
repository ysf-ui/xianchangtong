"""可复现的演示脚本。

用固定时钟跑完整业务链路：注册、建活动、审核发布、报名、候补、撤回、
递补、验票、统计导出、通知与审计。``python run.py --demo`` 的输出就是
实验报告里的运行结果。
"""

from __future__ import annotations

import tempfile
from datetime import datetime
from pathlib import Path

from xianchangtong.application import Application
from xianchangtong.domain.clock import FixedClock, format_display
from xianchangtong.domain.enums import Role


def _title(text: str) -> None:
    """打印步骤标题。"""
    print()
    print("=" * 72)
    print(text)
    print("=" * 72)


def _line(label: str, value: object) -> None:
    """打印一条键值，按中文占两格的宽度对齐。"""
    width = sum(2 if ord(char) > 127 else 1 for char in label)
    print(f"  {label}{' ' * max(1, 20 - width)}{value}")


def run_demo(verbose: bool = True) -> dict[str, object]:
    """跑完演示流程，返回关键结果，便于测试复用。"""
    clock = FixedClock(datetime(2026, 11, 20, 9, 0))
    with tempfile.TemporaryDirectory() as tmp:
        db_path = str(Path(tmp) / "demo.db")
        app = Application(db_path, clock)
        try:
            result = _scenario(app, verbose)
        finally:
            app.close()
    return result


def _scenario(app: Application, verbose: bool) -> dict[str, object]:
    """按顺序执行演示步骤。"""
    if verbose:
        _title("步骤 1 / 注册账号（参与者自助注册，工作角色由管理员授予）")
    alice = app.auth.register("alice", "pass1234")
    bob = app.auth.register("bob", "pass1234")
    carol = app.auth.register("carol", "pass1234")
    dave = app.auth.register("dave", "pass1234")
    app.auth.register("gate01", "gate1234")
    app.auth.register("org001", "org12345")
    app.auth.register("admin", "admin123")
    if verbose:
        for account in (alice, bob, carol, dave):
            _line("账号", f"{account.code} {account.nickname}")
        print("  管理员与组织者账号：admin / org001，密码见 README")

    admin_token, admin = app.login("admin", "admin123")
    app.bootstrap_admin("admin")
    admin = app.actor(admin_token)
    org_token, org = app.login("org001", "org12345")

    if verbose:
        _title("步骤 2 / 组织者创建活动草稿")
    event = app.events.create_draft(
        org,
        title="创意编程工作坊 · 2026 冬季场",
        description=(
            "面向零基础同学的半天工作坊，从一个小游戏开始，"
            "现场完成可运行的原型。请自带电脑，场地提供电源与网络。"
        ),
        category="工作坊",
        city="北京",
    )
    main_session = app.events.add_session(
        org,
        event.id,
        venue="主会场 · 创新中心 A101",
        capacity=3,
        open_at=datetime(2026, 11, 20, 9, 0),
        deadline=datetime(2026, 11, 30, 20, 0),
        starts_at=datetime(2026, 12, 1, 14, 0),
        ends_at=datetime(2026, 12, 1, 16, 0),
    )
    app.events.add_tier(org, event.id, main_session.id, "标准票", 2)
    app.events.add_tier(org, event.id, main_session.id, "学生票", 1)
    online = app.events.add_session(
        org,
        event.id,
        venue="线上直播 · 腾讯会议",
        capacity=20,
        open_at=datetime(2026, 11, 20, 9, 0),
        deadline=datetime(2026, 12, 2, 12, 0),
        starts_at=datetime(2026, 12, 2, 19, 0),
        ends_at=datetime(2026, 12, 2, 20, 30),
    )
    app.events.add_tier(org, event.id, online.id, "线上票", 20)
    if verbose:
        _line("活动编号", event.code)
        _line("场次 1", f"{main_session.venue}，容量 3，配额 2 + 1")
        _line("场次 2", f"{online.venue}，容量 20")

    if verbose:
        _title("步骤 3 / 提交审核 → 管理员审核通过 → 组织者发布")
    app.events.submit_review(org, event.id)
    pending = app.events.pending_reviews(admin)
    revision_id = int(pending[0]["id"])
    app.events.review_revision(admin, revision_id, approve=True)
    published = app.events.publish(org, event.id)
    if verbose:
        _line("活动状态", published.status.label)
        _line("审核队列", f"{len(pending)} 条，不能自审：{pending[0]['can_review']}")

    app.grant_role(admin, "gate01", Role.GATE, session_id=main_session.id)
    gate_token, gate = app.login("gate01", "gate1234")

    if verbose:
        _title("步骤 4 / 参与者按关键词与分类查询活动")
    found = app.events.search(org, keyword="编程", category="工作坊")
    if verbose:
        _line("命中数量", found["total"])
        for card in found["items"]:
            _line(
                "活动卡片",
                f"{card['title']} | {card['starts_text']} | "
                f"{card['state']} | 余量 {card['remaining']}",
            )

    if verbose:
        _title("步骤 5 / 报名：两个确认，一个候补")
    alice_token, alice_actor = app.login("alice", "pass1234")
    bob_token, bob_actor = app.login("bob", "pass1234")
    carol_token, carol_actor = app.login("carol", "pass1234")
    dave_token, dave_actor = app.login("dave", "pass1234")
    detail = app.events.detail(event.id)
    tiers = detail["sessions"][0]["tiers"]
    standard = next(tier for tier in tiers if tier["name"] == "标准票")
    student = next(tier for tier in tiers if tier["name"] == "学生票")

    first = app.booking.enroll(
        alice_actor, main_session.id, standard["id"], "req-enroll-alice-1"
    )
    second = app.booking.enroll(
        bob_actor, main_session.id, standard["id"], "req-enroll-bob-1"
    )
    third = app.booking.enroll(
        carol_actor, main_session.id, student["id"], "req-enroll-carol-1"
    )
    fourth = app.booking.enroll(
        dave_actor,
        main_session.id,
        standard["id"],
        "req-enroll-dave-1",
        allow_waitlist=True,
    )
    if verbose:
        _line("alice", f"{first['kind']}，票码 {first['ticket_code']}")
        _line("bob", f"{second['kind']}，票码 {second['ticket_code']}")
        _line("carol", f"{third['kind']}，票码 {third['ticket_code']}")
        _line(
            "dave",
            f"{fourth['kind']}，队号 {fourth['queue_number']}，"
            f"前面 {fourth['position'] - 1} 人",
        )

    if verbose:
        _title("步骤 6 / 同标识同参数重放：返回原结果，不重复报名")
    replay = app.booking.enroll(
        alice_actor, main_session.id, standard["id"], "req-enroll-alice-1"
    )
    if verbose:
        _line("重放结果", replay["kind"])
        _line("是否同一条", replay["enrollment_id"] == first["enrollment_id"])

    if verbose:
        _title("步骤 7 / alice 撤回，释放名额并触发递补任务")
    withdrawn = app.booking.withdraw(
        alice_actor,
        int(first["enrollment_id"]),
        "临时出差，无法到场",
        "req-withdraw-alice-1",
    )
    if verbose:
        _line("撤回结果", f"{withdrawn['kind']}，释放名额 {withdrawn['released']}")
        _line("待执行任务", app.scheduler.pending_count())
    app.scheduler.run_until_idle()

    dave_after = app.booking.list_mine(dave_actor)
    dave_record = dave_after[0]
    if verbose:
        _line(
            "dave 状态",
            f"{dave_record['status_label']}，票码 {dave_record['opaque_code']}",
        )
        _line("dave 通知", f"{len(app.notices.list_mine(dave_actor))} 条")

    if verbose:
        _title("步骤 8 / 开场前 30 分钟内验票，重复扫描保留首次时间")
    clock = app.clock
    assert isinstance(clock, FixedClock)
    clock.set(datetime(2026, 12, 1, 13, 45))
    dave_ticket = app.booking.ticket_for(dave_actor, int(dave_record["id"]))
    accepted = app.ticketing.check_in(gate, main_session.id, str(dave_ticket))
    repeated = app.ticketing.check_in(gate, main_session.id, str(dave_ticket))
    if verbose:
        _line("首次验票", f"{accepted['kind']}，{accepted['message']}")
        _line(
            "重复扫描",
            f"{repeated['kind']}，{format_display(repeated['checked_in_at'])}",
        )

    if verbose:
        _title("步骤 9 / 场次统计与名单导出")
    stats = app.reporting.session_stats(org, main_session.id)
    if verbose:
        _line("容量 / 已分配", f"{stats['capacity']} / {stats['allocated']}")
        _line(
            "已验票 / 已确认 / 候补",
            f"{stats['checked_in']} / {stats['confirmed']} / {stats['waitlisted']}",
        )
        _line("到场率", stats["attendance_text"])
    export = app.reporting.export_csv(org, main_session.id)
    if verbose:
        _line("导出文件", export["filename"])
        print()
        for line in export["text"].splitlines():
            print(f"    {line}")

    if verbose:
        _title("步骤 10 / 站内通知与审计检索")
    notices = app.notices.list_mine(dave_actor)
    if verbose:
        for notice in notices:
            _line(
                "通知",
                f"{notice['kind_label']} | {notice['title_snapshot']} | "
                f"入口可用 {notice['entry_enabled']}",
            )
    audit = app.audit.query(admin, page_size=5)
    if verbose:
        _line("审计条数", audit["total"])
        for item in audit["items"][:5]:
            _line(
                "审计",
                f"{item['action']} | {item['result_label']} | {item['state_change']}",
            )

    if verbose:
        _title("步骤 11 / 场次结束后自动标记缺席，重算到场率")
    clock.set(datetime(2026, 12, 1, 16, 30))
    app.scheduler.run_until_idle()
    final_stats = app.reporting.session_stats(org, main_session.id)
    if verbose:
        _line(
            "已验票 / 缺席",
            f"{final_stats['checked_in']} / {final_stats['absent']}",
        )
        _line("到场率", final_stats["attendance_text"])

    if verbose:
        _title("步骤 12 / 未开场活动整场取消，报名与票码一起失效")
    cancel_event = app.events.create_draft(
        org,
        title="社区读书会 · 冬季共读",
        description="共读一本书，现场交换笔记。",
        category="读书会",
        city="北京",
    )
    cancel_session = app.events.add_session(
        org,
        cancel_event.id,
        venue="社区图书馆 · 二层",
        capacity=10,
        open_at=datetime(2026, 11, 20, 9, 0),
        deadline=datetime(2026, 12, 5, 20, 0),
        starts_at=datetime(2026, 12, 6, 14, 0),
        ends_at=datetime(2026, 12, 6, 16, 0),
    )
    app.events.add_tier(org, cancel_event.id, cancel_session.id, "免费票", 10)
    app.events.submit_review(org, cancel_event.id)
    second_pending = app.events.pending_reviews(admin)
    app.events.review_revision(admin, int(second_pending[0]["id"]), approve=True)
    app.events.publish(org, cancel_event.id)
    cancel_detail = app.events.detail(cancel_event.id)
    cancel_tier_id = int(cancel_detail["sessions"][0]["tiers"][0]["id"])
    bob_access = app.booking.enroll(
        bob_actor, cancel_session.id, cancel_tier_id, "req-enroll-bob-book"
    )
    affected = app.events.cancel_event(org, cancel_event.id, "主讲人临时有事")
    app.scheduler.run_until_idle()
    canceled_notice = [
        item for item in app.notices.list_mine(bob_actor) if item["kind"] == "CANCELED"
    ]
    if verbose:
        _line("取消影响", f"{affected} 条报名转已取消")
        _line("bob 报名状态", app.booking.list_mine(bob_actor)[0]["status_label"])
        _line("取消通知", f"{len(canceled_notice)} 条")
        print()
        print("演示结束。")

    return {
        "event_id": event.id,
        "enrollment_id": first["enrollment_id"],
        "promoted_ticket": dave_record.get("opaque_code"),
        "stats": final_stats,
        "export_text": export["text"],
        "audit_total": audit["total"],
        "notice_count": len(notices),
        "canceled": affected,
        "bob_canceled": bob_access["kind"],
    }


if __name__ == "__main__":  # pragma: no cover
    run_demo()
