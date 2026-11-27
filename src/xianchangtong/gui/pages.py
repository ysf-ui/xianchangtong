"""业务页面。

每个页面只依赖 ``window``（主窗口）和 ``Application``，不直接碰数据库。
页面统一实现 ``refresh``，登录、切换角色和每次写操作之后由主窗口统一调用。
"""

from __future__ import annotations

import tkinter as tk
import uuid
from pathlib import Path
from tkinter import filedialog, ttk

from xianchangtong.domain.clock import format_display, parse_iso
from xianchangtong.domain.enums import EnrollmentStatus, Role
from xianchangtong.domain.errors import DomainError
from xianchangtong.gui import theme
from xianchangtong.gui.dialogs import (
    EventDetailDialog,
    NewEventDialog,
    ReasonDialog,
    RevisionDialog,
    SessionManagerDialog,
)

CATEGORIES = ("全部", "工作坊", "讲座", "开放日", "读书会", "城市漫步", "展览", "其他")
CITIES = ("全部", "北京", "上海", "广州", "深圳", "杭州", "成都")


class BasePage(ttk.Frame):
    """页面基类。"""

    def __init__(self, parent: tk.Misc, window) -> None:
        super().__init__(parent, padding=12)
        self.window = window
        self.app = window.app
        self.actor = window.actor
        self.build()

    def build(self) -> None:
        """子类构建控件。"""

    def refresh(self) -> None:
        """子类刷新数据。"""


class BrowsePage(BasePage):
    """活动查询。"""

    def build(self) -> None:
        filters = ttk.Frame(self)
        filters.pack(fill="x")
        ttk.Label(filters, text="关键词").pack(side="left")
        self.keyword = ttk.Entry(filters, width=16)
        self.keyword.pack(side="left", padx=(4, 10))
        self.keyword.bind("<Return>", lambda _event: self._search())
        ttk.Label(filters, text="分类").pack(side="left")
        self.category = ttk.Combobox(
            filters, values=CATEGORIES, state="readonly", width=10
        )
        self.category.current(0)
        self.category.pack(side="left", padx=(4, 10))
        ttk.Label(filters, text="城市").pack(side="left")
        self.city = ttk.Combobox(filters, values=CITIES, state="readonly", width=8)
        self.city.current(0)
        self.city.pack(side="left", padx=(4, 10))
        ttk.Label(filters, text="日期").pack(side="left")
        self.date_from = ttk.Entry(filters, width=11)
        self.date_from.pack(side="left", padx=(4, 2))
        ttk.Label(filters, text="至").pack(side="left")
        self.date_to = ttk.Entry(filters, width=11)
        self.date_to.pack(side="left", padx=(2, 10))
        self.available = tk.BooleanVar(value=False)
        ttk.Checkbutton(filters, text="只看有余量", variable=self.available).pack(
            side="left"
        )
        ttk.Button(
            filters, text="查询", style="Primary.TButton", command=self._search
        ).pack(side="left", padx=8)

        info = ttk.Frame(self)
        info.pack(fill="x", pady=(8, 4))
        self.summary = ttk.Label(info, text="", style="Muted.TLabel")
        self.summary.pack(side="left")
        self.page = 1
        ttk.Button(info, text="上一页", command=self._prev).pack(side="right")
        ttk.Button(info, text="下一页", command=self._next).pack(
            side="right", padx=(0, 6)
        )

        frame, self.tree = theme.make_table(
            self,
            (
                ("code", "编号", 84),
                ("title", "活动", 300),
                ("category", "分类", 80),
                ("city", "城市", 70),
                ("start", "最近场次", 140),
                ("state", "报名状态", 80),
                ("remaining", "余量", 56),
            ),
            height=12,
        )
        frame.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda _event: self._open_detail())

        actions = ttk.Frame(self)
        actions.pack(fill="x", pady=(8, 0))
        ttk.Button(actions, text="查看详情 / 报名", command=self._open_detail).pack(
            side="left"
        )
        ttk.Label(
            actions,
            text="游客也能浏览；报名、撤票和通知需要登录。",
            style="Muted.TLabel",
        ).pack(side="left", padx=12)
        self._items: dict[str, dict[str, object]] = {}

    def refresh(self) -> None:
        """按上次条件重新查询。"""
        self._search()

    def _search(self) -> None:
        try:
            result = self.app.events.search(
                self.actor,
                keyword=self.keyword.get(),
                category="" if self.category.get() == "全部" else self.category.get(),
                city="" if self.city.get() == "全部" else self.city.get(),
                date_from=self.date_from.get().strip(),
                date_to=self.date_to.get().strip(),
                available_only=bool(self.available.get()),
                page=self.page,
                page_size=8,
            )
        except DomainError as exc:
            theme.show_error(self, exc)
            return
        theme.clear_tree(self.tree)
        self._items = {}
        for card in result["items"]:
            iid = str(card["id"])
            self._items[iid] = card
            self.tree.insert(
                "",
                "end",
                iid=iid,
                values=(
                    card["code"],
                    card["title"],
                    card["category"],
                    card["city"],
                    card["starts_text"],
                    card["state"],
                    card["remaining"],
                ),
            )
        total = int(result["total"])
        pages = max(
            1, (total + int(result["page_size"]) - 1) // int(result["page_size"])
        )
        self.summary.configure(
            text=f"共 {total} 个活动，第 {self.page}/{pages} 页"
            + ("" if total else "；没有符合条件的活动，试试放宽筛选")
        )

    def _prev(self) -> None:
        if self.page > 1:
            self.page -= 1
            self._search()

    def _next(self) -> None:
        self.page += 1
        self._search()

    def _open_detail(self) -> None:
        selection = self.tree.selection()
        if not selection:
            theme.info(self, "请先在列表里选择一个活动")
            return
        EventDetailDialog(self.window.root, self.window, int(selection[0]))


class MinePage(BasePage):
    """我的报名与电子票。"""

    def build(self) -> None:
        frame, self.tree = theme.make_table(
            self,
            (
                ("code", "报名编号", 90),
                ("title", "活动", 220),
                ("session", "场次", 150),
                ("tier", "票种", 80),
                ("status", "状态", 80),
                ("hint", "票码 / 说明", 220),
            ),
            height=9,
        )
        frame.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda _event: self._select())

        panel = ttk.LabelFrame(self, text="电子票", padding=10)
        panel.pack(fill="x", pady=(10, 0))
        self.ticket_label = ttk.Label(
            panel, text="选择一条报名记录查看票码", style="Section.TLabel"
        )
        self.ticket_label.pack(anchor="w")
        self.ticket_hint = ttk.Label(panel, text="", style="Muted.TLabel")
        self.ticket_hint.pack(anchor="w", pady=(2, 6))
        withdraw_row = ttk.Frame(panel)
        withdraw_row.pack(fill="x")
        ttk.Label(withdraw_row, text="撤回原因").pack(side="left")
        self.reason = ttk.Entry(withdraw_row, width=30)
        self.reason.pack(side="left", padx=6)
        ttk.Button(withdraw_row, text="撤回当前报名", command=self._withdraw).pack(
            side="left"
        )
        ttk.Label(
            withdraw_row,
            text="截止前可撤回；已确认报名撤回后名额自动递补",
            style="Muted.TLabel",
        ).pack(side="left", padx=10)
        self._rows: dict[str, dict[str, object]] = {}

    def refresh(self) -> None:
        theme.clear_tree(self.tree)
        self._rows = {}
        for row in self.app.booking.list_mine(self.actor):
            iid = str(row["id"])
            self._rows[iid] = row
            ticket = row.get("opaque_code") if row.get("ticket_visible") else None
            display = ticket or row.get("hint", "")
            self.tree.insert(
                "",
                "end",
                iid=iid,
                values=(
                    row["code"],
                    row["title_snapshot"],
                    row["venue"],
                    row["tier_snapshot"],
                    row["status_label"],
                    display,
                ),
            )
        self.ticket_label.configure(text="选择一条报名记录查看票码")
        self.ticket_hint.configure(text="")

    def _select(self) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        row = self._rows.get(selection[0])
        if row is None:
            return
        if row.get("ticket_visible"):
            self.ticket_label.configure(text=f"票码 {row['opaque_code']}")
            self.ticket_hint.configure(text=row.get("hint", ""))
        else:
            self.ticket_label.configure(text="当前没有可用票码")
            self.ticket_hint.configure(text=row.get("hint", ""))

    def _withdraw(self) -> None:
        selection = self.tree.selection()
        if not selection:
            theme.info(self, "请先选择要撤回的报名")
            return
        try:
            result = self.app.booking.withdraw(
                self.actor,
                int(selection[0]),
                self.reason.get(),
                f"ui-withdraw-{uuid.uuid4().hex[:10]}",
            )
            self.window.run_jobs()
            self.window.refresh_all()
            theme.info(
                self,
                "已撤回，名额已释放" if result["released"] else "已退出候补队列",
            )
        except DomainError as exc:
            theme.show_error(self, exc)


class NoticePage(BasePage):
    """站内通知。"""

    def build(self) -> None:
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        self.unread = ttk.Label(bar, text="", style="Muted.TLabel")
        self.unread.pack(side="left")
        ttk.Button(bar, text="标记已读", command=self._mark_read).pack(side="right")
        frame, self.tree = theme.make_table(
            self,
            (
                ("time", "时间", 140),
                ("kind", "类型", 90),
                ("title", "活动", 260),
                ("enrollment", "报名状态", 90),
                ("entry", "入口", 80),
            ),
            height=12,
        )
        frame.pack(fill="both", expand=True, pady=(8, 0))
        self._rows: dict[str, dict[str, object]] = {}

    def refresh(self) -> None:
        theme.clear_tree(self.tree)
        self._rows = {}
        for notice in self.app.notices.list_mine(self.actor):
            iid = str(notice["id"])
            self._rows[iid] = notice
            self.tree.insert(
                "",
                "end",
                iid=iid,
                values=(
                    format_display(parse_iso(notice["occurred_at"])),
                    notice["kind_label"],
                    notice["title_snapshot"],
                    EnrollmentStatus(str(notice["enrollment_status"])).label,
                    "可用" if notice["entry_enabled"] else "已失效",
                ),
            )
        self.unread.configure(
            text=f"未读 {self.app.notices.unread_count(self.actor)} 条"
        )

    def _mark_read(self) -> None:
        selection = self.tree.selection()
        if not selection:
            theme.info(self, "请选择一条通知")
            return
        self.app.notices.mark_read(self.actor, int(selection[0]))
        self.refresh()


class OrganizerPage(BasePage):
    """组织者工作台。"""

    def build(self) -> None:
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        for text, command in (
            ("新建活动", self._new_event),
            ("编辑场次票种", self._edit_sessions),
            ("提交审核", self._submit),
            ("发布", self._publish),
            ("简介修订", self._revise),
            ("取消活动", self._cancel),
        ):
            ttk.Button(bar, text=text, command=command).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="刷新", command=self.refresh).pack(side="right")
        frame, self.tree = theme.make_table(
            self,
            (
                ("code", "编号", 90),
                ("title", "活动", 320),
                ("status", "状态", 100),
                ("version", "版本", 60),
                ("city", "城市", 80),
            ),
            height=12,
        )
        frame.pack(fill="both", expand=True, pady=(8, 0))
        ttk.Label(
            self,
            text="草稿可暂存；提交审核前至少一个场次、每场次至少一个票种，配额之和不超过容量。",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(8, 0))
        self._rows: dict[str, dict[str, object]] = {}

    def refresh(self) -> None:
        theme.clear_tree(self.tree)
        self._rows = {}
        for item in self.app.events.list_owned(self.actor):
            iid = str(item["id"])
            self._rows[iid] = item
            self.tree.insert(
                "",
                "end",
                iid=iid,
                values=(
                    item["code"],
                    item["title"],
                    item["status_label"],
                    item["version"],
                    item["city"],
                ),
            )

    def _selected(self) -> int | None:
        selection = self.tree.selection()
        if not selection:
            theme.info(self, "请先选择一个活动")
            return None
        return int(selection[0])

    def _new_event(self) -> None:
        NewEventDialog(self.window.root, self.window)

    def _edit_sessions(self) -> None:
        event_id = self._selected()
        if event_id is not None:
            SessionManagerDialog(self.window.root, self.window, event_id)

    def _submit(self) -> None:
        event_id = self._selected()
        if event_id is None:
            return
        try:
            self.app.events.submit_review(self.actor, event_id)
            self.window.refresh_all()
            theme.info(self, "已提交审核")
        except DomainError as exc:
            theme.show_error(self, exc)

    def _publish(self) -> None:
        event_id = self._selected()
        if event_id is None:
            return
        if not theme.confirmation(
            self, "发布活动", "发布后时间、地点和票种配额将锁定，确认发布？"
        ):
            return
        try:
            self.app.events.publish(self.actor, event_id)
            self.window.refresh_all()
            theme.info(self, "活动已发布")
        except DomainError as exc:
            theme.show_error(self, exc)

    def _revise(self) -> None:
        event_id = self._selected()
        if event_id is not None:
            RevisionDialog(self.window.root, self.window, event_id)

    def _cancel(self) -> None:
        event_id = self._selected()
        if event_id is None:
            return
        ReasonDialog(
            self.window.root,
            "取消活动",
            "整场取消要求所有场次均未开场，取消原因会发给已报名的参与者。",
            lambda reason: (
                self.app.events.cancel_event(self.actor, event_id, reason),
                self.window.run_jobs(),
                self.window.refresh_all(),
            ),
        )


class ReviewPage(BasePage):
    """管理员审核与角色授权。"""

    def build(self) -> None:
        ttk.Label(self, text="待审核版本", style="Section.TLabel").pack(anchor="w")
        frame, self.pending = theme.make_table(
            self,
            (
                ("code", "活动", 100),
                ("title", "标题", 230),
                ("version", "版本", 60),
                ("organizer", "组织者", 90),
                ("reviewable", "可审核", 70),
            ),
            height=5,
        )
        frame.pack(fill="both", expand=True, pady=(4, 6))
        review_bar = ttk.Frame(self)
        review_bar.pack(fill="x")
        ttk.Button(
            review_bar, text="通过", style="Primary.TButton", command=self._approve
        ).pack(side="left")
        ttk.Button(review_bar, text="驳回", command=self._reject).pack(
            side="left", padx=8
        )
        self.review_hint = ttk.Label(review_bar, text="", style="Muted.TLabel")
        self.review_hint.pack(side="left", padx=10)

        grant = ttk.LabelFrame(self, text="授予工作角色", padding=8)
        grant.pack(fill="x", pady=(10, 6))
        ttk.Label(grant, text="账号").grid(row=0, column=0, sticky="e")
        self.account_box = ttk.Combobox(grant, state="readonly", width=22)
        self.account_box.grid(row=0, column=1, padx=4)
        ttk.Label(grant, text="角色").grid(row=0, column=2, sticky="e")
        self.role_box = ttk.Combobox(
            grant,
            values=[Role.ORGANIZER.label, Role.GATE.label, Role.PLATFORM_ADMIN.label],
            state="readonly",
            width=12,
        )
        self.role_box.current(0)
        self.role_box.grid(row=0, column=3, padx=4)
        self.role_box.bind("<<ComboboxSelected>>", lambda _event: self._sync_scope())
        ttk.Label(grant, text="活动").grid(row=0, column=4, sticky="e")
        self.event_box = ttk.Combobox(grant, state="readonly", width=20)
        self.event_box.grid(row=0, column=5, padx=4)
        self.event_box.bind(
            "<<ComboboxSelected>>", lambda _event: self._sync_sessions()
        )
        ttk.Label(grant, text="场次").grid(row=0, column=6, sticky="e")
        self.session_box = ttk.Combobox(grant, state="readonly", width=24)
        self.session_box.grid(row=0, column=7, padx=4)
        ttk.Button(grant, text="授权", command=self._grant).grid(
            row=0, column=8, padx=6
        )

        ttk.Label(self, text="现有授权", style="Section.TLabel").pack(anchor="w")
        frame, self.grants = theme.make_table(
            self,
            (
                ("account", "账号", 140),
                ("role", "角色", 90),
                ("scope", "范围", 240),
                ("time", "授予时间", 130),
            ),
            height=6,
        )
        frame.pack(fill="both", expand=True, pady=(4, 0))
        ttk.Button(self, text="撤销选中授权", command=self._revoke).pack(
            anchor="w", pady=(6, 0)
        )
        self._accounts: list[dict[str, object]] = []
        self._events: list[dict[str, object]] = []
        self._grant_rows: dict[str, dict[str, object]] = {}

    def refresh(self) -> None:
        theme.clear_tree(self.pending)
        for item in self.app.events.pending_reviews(self.actor):
            self.pending.insert(
                "",
                "end",
                iid=str(item["id"]),
                values=(
                    item["event_code"],
                    item["title"],
                    item["version"],
                    item["organizer_name"],
                    "是" if item["can_review"] else "不可自审",
                ),
            )
        self.review_hint.configure(text=f"{len(self.pending.get_children())} 条待审")
        accounts = self.app.auth.list_accounts(self.actor)
        self._accounts = [
            {"id": account.id, "label": f"{account.nickname} ({account.code})"}
            for account in accounts
        ]
        self.account_box["values"] = [item["label"] for item in self._accounts]
        if self._accounts:
            self.account_box.current(0)
        self._events = [
            {"id": event.id, "label": event.code}
            for event in self.app.events.events.list_all()
        ]
        self.event_box["values"] = [item["label"] for item in self._events]
        self._sync_scope()
        self._load_grants()

    def _sync_scope(self) -> None:
        is_gate = self.role_box.get() == Role.GATE.label
        self.event_box.configure(state="readonly" if not is_gate else "disabled")
        self.session_box.configure(state="readonly" if is_gate else "disabled")
        if is_gate:
            self._sync_sessions()

    def _sync_sessions(self) -> None:
        sessions = []
        selection = self.event_box.current()
        if selection >= 0:
            event_id = int(self._events[selection]["id"])
            for session in self.app.events.sessions.list_by_event(event_id):
                sessions.append(
                    {
                        "id": session.id,
                        "label": f"{session.sequence_no} · {session.venue}",
                    }
                )
        self._sessions = sessions
        self.session_box["values"] = [item["label"] for item in sessions]
        if sessions:
            self.session_box.current(0)

    def _approve(self) -> None:
        selection = self.pending.selection()
        if not selection:
            theme.info(self, "请选择待审版本")
            return
        try:
            self.app.events.review_revision(self.actor, int(selection[0]), approve=True)
            self.window.refresh_all()
        except DomainError as exc:
            theme.show_error(self, exc)

    def _reject(self) -> None:
        selection = self.pending.selection()
        if not selection:
            theme.info(self, "请选择待审版本")
            return
        revision_id = int(selection[0])

        def submit(reason: str) -> None:
            self.app.events.review_revision(
                self.actor, revision_id, approve=False, reason=reason
            )
            self.window.refresh_all()

        ReasonDialog(
            self.window.root, "驳回版本", "填写驳回原因，组织者会看到这段说明。", submit
        )

    def _grant(self) -> None:
        account_index = self.account_box.current()
        if account_index < 0:
            theme.info(self, "请选择账号")
            return
        account_id = int(self._accounts[account_index]["id"])
        role_label = self.role_box.get()
        role = {
            Role.ORGANIZER.label: Role.ORGANIZER,
            Role.GATE.label: Role.GATE,
            Role.PLATFORM_ADMIN.label: Role.PLATFORM_ADMIN,
        }[role_label]
        event_id = None
        session_id = None
        if role is Role.ORGANIZER:
            if self.event_box.current() < 0:
                theme.info(self, "组织者授权需要选择活动")
                return
            event_id = int(self._events[self.event_box.current()]["id"])
        if role is Role.GATE:
            if not getattr(self, "_sessions", None) or self.session_box.current() < 0:
                theme.info(self, "检票授权需要选择场次")
                return
            session_id = int(self._sessions[self.session_box.current()]["id"])
        try:
            self.app.auth.grant(self.actor, account_id, role, event_id, session_id)
            self.window.refresh_all()
        except DomainError as exc:
            theme.show_error(self, exc)

    def _load_grants(self) -> None:
        theme.clear_tree(self.grants)
        self._grant_rows = {}
        for item in self.app.auth.list_grants(self.actor):
            role = Role(str(item["role"])).label
            scope = "全平台"
            if item["event_code"]:
                scope = f"活动 {item['event_code']}"
            if item["venue"]:
                scope = f"场次 {item['venue']}"
            iid = str(item["id"])
            self._grant_rows[iid] = item
            self.grants.insert(
                "",
                "end",
                iid=iid,
                values=(
                    f"{item['nickname']} ({item['account_code']})",
                    role,
                    scope,
                    format_display(parse_iso(item["granted_at"])),
                ),
            )

    def _revoke(self) -> None:
        selection = self.grants.selection()
        if not selection:
            theme.info(self, "请选择一条授权")
            return
        try:
            self.app.auth.revoke_grant(self.actor, int(selection[0]))
            self.window.refresh_all()
        except DomainError as exc:
            theme.show_error(self, exc)


class GatePage(BasePage):
    """场次在线验票。"""

    def build(self) -> None:
        top = ttk.Frame(self)
        top.pack(fill="x")
        ttk.Label(top, text="场次").pack(side="left")
        self.session_box = ttk.Combobox(top, state="readonly", width=46)
        self.session_box.pack(side="left", padx=6)
        self.session_box.bind(
            "<<ComboboxSelected>>", lambda _event: self._load_summary()
        )
        ttk.Button(top, text="刷新", command=self.refresh).pack(side="left")
        self.window_label = ttk.Label(self, text="", style="Muted.TLabel")
        self.window_label.pack(anchor="w", pady=(6, 0))

        card = ttk.LabelFrame(self, text="扫码或手工输入票码", padding=14)
        card.pack(fill="x", pady=10)
        self.code_entry = ttk.Entry(card, width=40, font=(theme.FONT_FAMILY, 14))
        self.code_entry.pack(side="left")
        self.code_entry.bind("<Return>", lambda _event: self._checkin())
        ttk.Button(
            card, text="验票", style="Primary.TButton", command=self._checkin
        ).pack(side="left", padx=10)
        self.result = ttk.Label(self, text="", style="Section.TLabel")
        self.result.pack(anchor="w")

        self.counts = ttk.Label(self, text="", style="Muted.TLabel")
        self.counts.pack(anchor="w", pady=(4, 0))
        self._sessions: list[dict[str, object]] = []

    def refresh(self) -> None:
        self._sessions = self.app.ticketing.sessions_for_scanner(self.actor)
        labels = [
            f"{item['event_code']} · {item['venue']} · "
            f"{format_display(item['starts_at'])}"
            for item in self._sessions
        ]
        self.session_box["values"] = labels
        if labels:
            self.session_box.current(0)
            self._load_summary()
        else:
            self.window_label.configure(text="当前账号没有检票授权，请联系管理员。")
            self.counts.configure(text="")
        self.code_entry.focus_set()

    def _current(self) -> dict[str, object] | None:
        index = self.session_box.current()
        if index < 0 or index >= len(self._sessions):
            return None
        return self._sessions[index]

    def _load_summary(self) -> None:
        session = self._current()
        if session is None:
            return
        summary = self.app.ticketing.session_gate_summary(int(session["id"]))
        self.window_label.configure(
            text=(
                f"核验窗口：开场前 30 分钟至场次结束 · "
                f"{format_display(session['starts_at'])} - "
                f"{format_display(session['ends_at'])}"
            )
        )
        self.counts.configure(
            text=(
                f"已验票 {summary['checked_in']} · 待入场 {summary['confirmed']} · "
                f"缺席 {summary['absent']}"
            )
        )

    def _checkin(self) -> None:
        session = self._current()
        if session is None:
            theme.info(self, "请选择一个场次")
            return
        try:
            result = self.app.ticketing.check_in(
                self.actor, int(session["id"]), self.code_entry.get()
            )
        except DomainError as exc:
            theme.show_error(self, exc)
            return
        style = {
            "ACCEPTED": "Ok.TLabel",
            "REPEATED": "Warn.TLabel",
            "REJECTED": "Error.TLabel",
        }[str(result["kind"])]
        self.result.configure(text=str(result["message"]), style=style)
        self.code_entry.delete(0, "end")
        self.code_entry.focus_set()
        self._load_summary()
        self.window.refresh_all()


class StatsPage(BasePage):
    """容量统计与名单导出。"""

    def build(self) -> None:
        top = ttk.Frame(self)
        top.pack(fill="x")
        ttk.Label(top, text="场次").pack(side="left")
        self.session_box = ttk.Combobox(top, state="readonly", width=52)
        self.session_box.pack(side="left", padx=6)
        self.session_box.bind("<<ComboboxSelected>>", lambda _event: self._load())
        ttk.Button(top, text="查询", command=self._load).pack(side="left")
        ttk.Button(
            top, text="导出 CSV", style="Primary.TButton", command=self._export
        ).pack(side="left", padx=8)

        stats = ttk.LabelFrame(self, text="容量与到场", padding=10)
        stats.pack(fill="x", pady=8)
        self.capacity = ttk.Label(stats, text="", style="Section.TLabel")
        self.capacity.pack(anchor="w")
        self.status_line = ttk.Label(stats, text="")
        self.status_line.pack(anchor="w", pady=(4, 0))
        self.rate = ttk.Label(stats, text="")
        self.rate.pack(anchor="w", pady=(4, 0))

        frame, self.preview = theme.make_table(
            self,
            (
                ("code", "报名编号", 100),
                ("user", "参与者", 100),
                ("tier", "票种", 100),
                ("created", "报名时间", 140),
                ("status", "状态", 90),
                ("checked", "首次验票", 140),
            ),
            height=9,
        )
        frame.pack(fill="both", expand=True)
        self._sessions: list[dict[str, object]] = []

    def refresh(self) -> None:
        self._sessions = self.app.reporting.sessions_for_stats(self.actor)
        labels = [
            f"{item['event_code']} · {item['venue']} · "
            f"{format_display(parse_iso(item['starts_at']))}"
            for item in self._sessions
        ]
        self.session_box["values"] = labels
        if labels:
            self.session_box.current(0)
            self._load()
        else:
            self.capacity.configure(text="没有可统计的场次")

    def _current(self) -> dict[str, object] | None:
        index = self.session_box.current()
        if index < 0 or index >= len(self._sessions):
            return None
        return self._sessions[index]

    def _load(self) -> None:
        session = self._current()
        if session is None:
            return
        stats = self.app.reporting.session_stats(self.actor, int(session["id"]))
        self.capacity.configure(
            text=f"场次容量 {stats['capacity']} · 票种配额合计 {stats['allocated']} · "
            f"未分配 {stats['unallocated']}"
        )
        self.status_line.configure(
            text=(
                f"已确认 {stats['confirmed']} · 已验票 {stats['checked_in']} · "
                f"缺席 {stats['absent']} · 候补 {stats['waitlisted']} · "
                f"撤回 {stats['withdrawn']} · 取消 {stats['canceled']}"
            )
        )
        self.rate.configure(
            text=f"应到 {stats['should_attend']} 人，到场率 {stats['attendance_text']}"
        )
        theme.clear_tree(self.preview)
        for row in self.app.reporting.preview(self.actor, int(session["id"]), 50):
            self.preview.insert(
                "",
                "end",
                values=(
                    row["code"],
                    row["account_code"],
                    row["tier_name"],
                    format_display(parse_iso(row["created_at"])),
                    row["status_label"],
                    format_display(parse_iso(row["checked_in_at"]))
                    if row.get("checked_in_at")
                    else "-",
                ),
            )

    def _export(self) -> None:
        session = self._current()
        if session is None:
            theme.info(self, "请先选择场次")
            return
        try:
            result = self.app.reporting.export_csv(self.actor, int(session["id"]))
        except DomainError as exc:
            theme.show_error(self, exc)
            return
        target = filedialog.asksaveasfilename(
            parent=self.window.root,
            title="保存名单",
            initialfile=str(result["filename"]),
            defaultextension=".csv",
            filetypes=[("CSV 文件", "*.csv")],
        )
        if not target:
            return
        Path(target).write_bytes(bytes(result["content"]))
        self.window.run_jobs()
        self.window.refresh_all()
        theme.info(self, f"已导出 {result['row_count']} 条到\n{target}")


class AuditPage(BasePage):
    """关键操作审计。"""

    def build(self) -> None:
        filters = ttk.Frame(self)
        filters.pack(fill="x")
        ttk.Label(filters, text="日期").pack(side="left")
        self.date_from = ttk.Entry(filters, width=11)
        self.date_from.pack(side="left", padx=(4, 2))
        ttk.Label(filters, text="至").pack(side="left")
        self.date_to = ttk.Entry(filters, width=11)
        self.date_to.pack(side="left", padx=(2, 8))
        ttk.Label(filters, text="动作").pack(side="left")
        self.action_box = ttk.Combobox(filters, state="readonly", width=20)
        self.action_box.pack(side="left", padx=(4, 8))
        ttk.Label(filters, text="结果").pack(side="left")
        self.result_box = ttk.Combobox(
            filters, values=["全部", "成功", "拒绝", "失败"], state="readonly", width=8
        )
        self.result_box.current(0)
        self.result_box.pack(side="left", padx=(4, 8))
        ttk.Label(filters, text="请求标识").pack(side="left")
        self.request_entry = ttk.Entry(filters, width=20)
        self.request_entry.pack(side="left", padx=(4, 8))
        ttk.Button(
            filters, text="检索", style="Primary.TButton", command=self.refresh
        ).pack(side="left")
        self.total = ttk.Label(self, text="", style="Muted.TLabel")
        self.total.pack(anchor="w", pady=(6, 4))
        frame, self.tree = theme.make_table(
            self,
            (
                ("time", "时间", 130),
                ("actor", "操作者", 100),
                ("action", "动作", 150),
                ("event", "活动", 80),
                ("result", "结果", 60),
                ("change", "状态变化 / 原因", 300),
            ),
            height=13,
        )
        frame.pack(fill="both", expand=True)
        ttk.Label(
            self,
            text="审计只读；查询范围按活动授权收敛，密码与完整票码不会出现在结果里。",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(8, 0))

    def refresh(self) -> None:
        actions = ["全部", *self.app.audit.actions()]
        self.action_box["values"] = actions
        if not self.action_box.get():
            self.action_box.current(0)
        result_map = {"全部": "", "成功": "SUCCESS", "拒绝": "DENIED", "失败": "FAILED"}
        try:
            data = self.app.audit.query(
                self.actor,
                action=""
                if self.action_box.get() in ("", "全部")
                else self.action_box.get(),
                result=result_map.get(self.result_box.get(), ""),
                date_from=self.date_from.get().strip(),
                date_to=self.date_to.get().strip(),
                request_id=self.request_entry.get().strip(),
                page_size=100,
            )
        except DomainError as exc:
            theme.show_error(self, exc)
            return
        theme.clear_tree(self.tree)
        for item in data["items"]:
            self.tree.insert(
                "",
                "end",
                values=(
                    format_display(parse_iso(item["created_at"])),
                    item["actor_name"] or "系统",
                    item["action"],
                    item["event_code"] or "-",
                    item["result_label"],
                    item["state_change"] or item["reason"] or "",
                ),
            )
        self.total.configure(text=f"共 {data['total']} 条记录")
