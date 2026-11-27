"""活动详情、草稿编辑与修订对话框。"""

from __future__ import annotations

import tkinter as tk
import uuid
from datetime import timedelta
from tkinter import ttk

from xianchangtong.domain.clock import format_display
from xianchangtong.domain.errors import DomainError
from xianchangtong.gui import theme


def _new_request_id(prefix: str) -> str:
    """生成请求标识，界面每次点击都是一次新请求。"""
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


class EventDetailDialog(tk.Toplevel):
    """活动详情与报名入口。"""

    def __init__(self, parent: tk.Misc, window, event_id: int) -> None:
        super().__init__(parent)
        self.window = window
        self.app = window.app
        self.actor = window.actor
        self.event_id = event_id
        self.title("活动详情与报名")
        self.geometry("860x640")
        self.configure(bg=theme.COLOR_BG)
        self.transient(parent)
        self._build()
        self.refresh()

    def _build(self) -> None:
        header = ttk.Frame(self, padding=(16, 12, 16, 4))
        header.pack(fill="x")
        self.title_label = ttk.Label(header, text="", style="Title.TLabel")
        self.title_label.pack(anchor="w")
        self.meta_label = ttk.Label(header, text="", style="Muted.TLabel")
        self.meta_label.pack(anchor="w", pady=(2, 0))

        body = ttk.Frame(self, padding=(16, 8))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=3)
        body.columnconfigure(1, weight=2)
        body.rowconfigure(0, weight=1)

        left = ttk.Frame(body)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        ttk.Label(left, text="活动简介", style="Section.TLabel").pack(anchor="w")
        self.description = tk.Text(
            left,
            height=6,
            wrap="word",
            font=theme.FONT_NORMAL,
            relief="solid",
            borderwidth=1,
            bg=theme.COLOR_CARD,
        )
        self.description.pack(fill="x", pady=(4, 10))
        self.description.configure(state="disabled")

        ttk.Label(left, text="场次", style="Section.TLabel").pack(anchor="w")
        frame, self.sessions = theme.make_table(
            left,
            (
                ("seq", "场次", 48),
                ("venue", "场地", 190),
                ("time", "时间", 150),
                ("remaining", "余量", 56),
                ("state", "状态", 70),
            ),
            height=6,
        )
        frame.pack(fill="both", expand=True, pady=(4, 0))
        self.sessions.bind("<<TreeviewSelect>>", lambda _event: self._load_tiers())

        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky="nsew")
        ttk.Label(right, text="票种与余量", style="Section.TLabel").pack(anchor="w")
        frame, self.tiers = theme.make_table(
            right,
            (
                ("name", "票种", 120),
                ("quota", "配额", 60),
                ("used", "已用", 60),
                ("left", "余量", 60),
            ),
            height=5,
        )
        frame.pack(fill="both", expand=True, pady=(4, 8))

        actions = ttk.Frame(right)
        actions.pack(fill="x", pady=(4, 0))
        self.enroll_button = ttk.Button(
            actions, text="报名", style="Primary.TButton", command=self._enroll
        )
        self.enroll_button.pack(side="left")
        self.waitlist_button = ttk.Button(
            actions, text="加入候补", command=lambda: self._enroll(waitlist=True)
        )
        self.waitlist_button.pack(side="left", padx=8)
        ttk.Button(actions, text="关闭", command=self.destroy).pack(side="right")

        self.feedback = ttk.Label(right, text="", wraplength=300, style="Muted.TLabel")
        self.feedback.pack(fill="x", pady=(10, 0))

    def refresh(self) -> None:
        """重新读取详情并刷新两张表。"""
        detail = self.app.events.detail(self.event_id)
        revision = detail["public_revision"]
        title = revision.title if revision else "（无公开版本）"
        event = detail["event"]
        self.title_label.configure(text=title)
        self.meta_label.configure(
            text=(
                f"{event.code} · {event.category} · {event.city} · "
                f"{detail['status_label']}"
            )
        )
        self.description.configure(state="normal")
        self.description.delete("1.0", "end")
        self.description.insert("1.0", revision.description if revision else "")
        self.description.configure(state="disabled")
        theme.clear_tree(self.sessions)
        for session in detail["sessions"]:
            self.sessions.insert(
                "",
                "end",
                iid=str(session["id"]),
                values=(
                    session["sequence_no"],
                    session["venue"],
                    session["time_text"],
                    session["remaining"],
                    session["state"],
                ),
            )
        first = self.sessions.get_children()
        if first:
            self.sessions.selection_set(first[0])
            self._load_tiers()

    def _selected_session(self) -> dict[str, object] | None:
        selection = self.sessions.selection()
        if not selection:
            return None
        detail = self.app.events.detail(self.event_id)
        return next(
            (item for item in detail["sessions"] if str(item["id"]) == selection[0]),
            None,
        )

    def _load_tiers(self) -> None:
        session = self._selected_session()
        theme.clear_tree(self.tiers)
        if session is None:
            return
        for tier in session["tiers"]:
            self.tiers.insert(
                "",
                "end",
                iid=str(tier["id"]),
                values=(
                    tier["name"],
                    tier["quota"],
                    tier["used"],
                    max(0, int(tier["quota"]) - int(tier["used"])),
                ),
            )

    def _enroll(self, waitlist: bool = False) -> None:
        session = self._selected_session()
        selection = self.tiers.selection()
        if session is None or not selection:
            theme.info(self, "请先选择场次和票种")
            return
        try:
            result = self.app.booking.enroll(
                self.actor,
                int(session["id"]),
                int(selection[0]),
                _new_request_id("ui-enroll"),
                allow_waitlist=waitlist,
            )
            if result["kind"] == "CONFIRMED":
                message = f"报名成功，票码 {result['ticket_code']}"
            else:
                message = f"已加入候补，队号 {result['queue_number']}"
            self.feedback.configure(text=message)
            self.window.run_jobs()
            self.window.refresh_all()
            self.refresh()
        except DomainError as exc:
            theme.show_error(self, exc)


class NewEventDialog(tk.Toplevel):
    """新建活动草稿。"""

    CATEGORIES = ("工作坊", "讲座", "开放日", "读书会", "城市漫步", "展览", "其他")
    CITIES = ("北京", "上海", "广州", "深圳", "杭州", "成都")

    def __init__(self, parent: tk.Misc, window) -> None:
        super().__init__(parent)
        self.window = window
        self.app = window.app
        self.actor = window.actor
        self.title("新建活动草稿")
        self.geometry("560x480")
        self.transient(parent)
        self.configure(bg=theme.COLOR_BG)
        form = ttk.Frame(self, padding=18)
        form.pack(fill="both", expand=True)
        form.columnconfigure(1, weight=1)

        self.title_entry = ttk.Entry(form)
        theme.add_field(form, 0, "活动标题", self.title_entry)
        self.category_box = ttk.Combobox(form, values=self.CATEGORIES, state="readonly")
        self.category_box.set(self.CATEGORIES[0])
        theme.add_field(form, 1, "分类", self.category_box)
        self.city_box = ttk.Combobox(form, values=self.CITIES, state="readonly")
        self.city_box.set(self.CITIES[0])
        theme.add_field(form, 2, "城市", self.city_box)
        self.description = theme.add_text(form, 3, "活动简介", height=8)
        self.description.insert(
            "1.0",
            "写清楚活动内容、适合人群和到场须知，提交审核前都能修改。",
        )
        buttons = ttk.Frame(form)
        buttons.grid(row=4, column=0, columnspan=2, sticky="e", pady=(14, 0))
        ttk.Button(buttons, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(
            buttons,
            text="创建并编辑场次",
            style="Primary.TButton",
            command=self._create,
        ).pack(side="right", padx=8)

    def _create(self) -> None:
        try:
            event = self.app.events.create_draft(
                self.actor,
                self.title_entry.get(),
                self.description.get("1.0", "end").strip(),
                self.category_box.get(),
                self.city_box.get(),
            )
        except DomainError as exc:
            theme.show_error(self, exc)
            return
        self.destroy()
        self.window.refresh_all()
        SessionManagerDialog(self.window.root, self.window, event.id)


class SessionManagerDialog(tk.Toplevel):
    """草稿阶段的场次与票种编辑。"""

    def __init__(self, parent: tk.Misc, window, event_id: int) -> None:
        super().__init__(parent)
        self.window = window
        self.app = window.app
        self.actor = window.actor
        self.event_id = event_id
        self.title("场次与票种")
        self.geometry("900x700")
        self.transient(parent)
        self.configure(bg=theme.COLOR_BG)
        self._build()
        self.refresh()

    def _build(self) -> None:
        header = ttk.Frame(self, padding=(16, 12, 16, 0))
        header.pack(fill="x")
        ttk.Label(header, text="场次与票种", style="Title.TLabel").pack(anchor="w")
        self.hint = ttk.Label(header, text="", style="Muted.TLabel")
        self.hint.pack(anchor="w")

        body = ttk.Frame(self, padding=(16, 8))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)

        left = ttk.Frame(body)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        ttk.Label(left, text="已有场次", style="Section.TLabel").pack(anchor="w")
        frame, self.session_tree = theme.make_table(
            left,
            (
                ("seq", "序号", 40),
                ("venue", "场地", 180),
                ("time", "开场", 130),
                ("capacity", "容量", 50),
            ),
            height=5,
        )
        frame.pack(fill="both", expand=True, pady=(4, 8))

        add_session = ttk.LabelFrame(left, text="新增场次", padding=8)
        add_session.pack(fill="x")
        add_session.columnconfigure(1, weight=1)
        self.venue_entry = ttk.Entry(add_session)
        self.venue_entry.insert(0, "主会场 · 报告厅")
        theme.add_field(add_session, 0, "场地", self.venue_entry)
        self.capacity_entry = ttk.Entry(add_session)
        self.capacity_entry.insert(0, "30")
        theme.add_field(add_session, 1, "容量", self.capacity_entry)
        now = self.app.clock.now().replace(second=0, microsecond=0)
        self.open_entry = ttk.Entry(add_session)
        self.open_entry.insert(0, now.strftime("%Y-%m-%d %H:%M"))
        theme.add_field(add_session, 2, "报名开始", self.open_entry)
        self.deadline_entry = ttk.Entry(add_session)
        self.deadline_entry.insert(
            0, (now + timedelta(days=5)).strftime("%Y-%m-%d %H:%M")
        )
        theme.add_field(add_session, 3, "报名截止", self.deadline_entry)
        self.start_entry = ttk.Entry(add_session)
        self.start_entry.insert(0, (now + timedelta(days=6)).strftime("%Y-%m-%d %H:%M"))
        theme.add_field(add_session, 4, "开场时间", self.start_entry)
        self.end_entry = ttk.Entry(add_session)
        self.end_entry.insert(
            0, (now + timedelta(days=6, hours=2)).strftime("%Y-%m-%d %H:%M")
        )
        theme.add_field(add_session, 5, "结束时间", self.end_entry)
        ttk.Button(add_session, text="新增场次", command=self._add_session).grid(
            row=6, column=1, sticky="e", pady=(6, 0)
        )

        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky="nsew")
        ttk.Label(right, text="场次票种", style="Section.TLabel").pack(anchor="w")
        frame, self.tier_tree = theme.make_table(
            right,
            (
                ("session", "场次", 60),
                ("name", "票种", 150),
                ("quota", "配额", 60),
            ),
            height=5,
        )
        frame.pack(fill="both", expand=True, pady=(4, 8))

        add_tier = ttk.LabelFrame(right, text="新增票种", padding=8)
        add_tier.pack(fill="x")
        add_tier.columnconfigure(1, weight=1)
        self.session_box = ttk.Combobox(add_tier, state="readonly")
        theme.add_field(add_tier, 0, "场次", self.session_box)
        self.tier_name = ttk.Entry(add_tier)
        self.tier_name.insert(0, "标准票")
        theme.add_field(add_tier, 1, "票种名", self.tier_name)
        self.quota_entry = ttk.Entry(add_tier)
        self.quota_entry.insert(0, "20")
        theme.add_field(add_tier, 2, "配额", self.quota_entry)
        ttk.Button(add_tier, text="新增票种", command=self._add_tier).grid(
            row=3, column=1, sticky="e", pady=(6, 0)
        )

        footer = ttk.Frame(self, padding=(16, 8, 16, 14))
        footer.pack(fill="x")
        ttk.Button(
            footer, text="提交审核", style="Primary.TButton", command=self._submit
        ).pack(side="left")
        ttk.Button(footer, text="关闭", command=self.destroy).pack(side="right")
        self.feedback = ttk.Label(footer, text="", style="Warn.TLabel")
        self.feedback.pack(side="left", padx=12)

    def refresh(self) -> None:
        """刷新场次、票种与活动状态。"""
        detail = self.app.events.detail(self.event_id)
        status = detail["status_label"]
        draft = detail["event"].status.value == "DRAFT"
        self.hint.configure(
            text=f"{detail['event'].code} · 当前状态 {status} · "
            + ("可编辑" if draft else "已锁定，只能在发布前修改")
        )
        theme.clear_tree(self.session_tree)
        theme.clear_tree(self.tier_tree)
        labels = []
        for session in detail["sessions"]:
            self.session_tree.insert(
                "",
                "end",
                iid=str(session["id"]),
                values=(
                    session["sequence_no"],
                    session["venue"],
                    format_display(session["starts_at"]),
                    session["capacity"],
                ),
            )
            labels.append(
                f"{session['sequence_no']} · {session['venue']} · "
                f"{format_display(session['starts_at'])}"
            )
            for tier in session["tiers"]:
                self.tier_tree.insert(
                    "",
                    "end",
                    iid=str(tier["id"]),
                    values=(session["sequence_no"], tier["name"], tier["quota"]),
                )
        self.session_box["values"] = labels
        if labels:
            self.session_box.current(0)
        for widget in (
            self.venue_entry,
            self.capacity_entry,
            self.open_entry,
            self.deadline_entry,
            self.start_entry,
            self.end_entry,
            self.tier_name,
            self.quota_entry,
        ):
            widget.configure(state="normal" if draft else "disabled")

    def _add_session(self) -> None:
        try:
            self.app.events.add_session(
                self.actor,
                self.event_id,
                self.venue_entry.get(),
                int(self.capacity_entry.get()),
                theme.parse_datetime(self.open_entry.get(), "报名开始"),
                theme.parse_datetime(self.deadline_entry.get(), "报名截止"),
                theme.parse_datetime(self.start_entry.get(), "开场时间"),
                theme.parse_datetime(self.end_entry.get(), "结束时间"),
            )
            self.feedback.configure(text="场次已新增")
            self.refresh()
        except (DomainError, ValueError) as exc:
            theme.show_error(self, exc)

    def _add_tier(self) -> None:
        labels = self.session_box["values"]
        if not labels:
            theme.info(self, "请先新增场次")
            return
        try:
            index = int(self.session_box.current())
            session_id = int(self.session_tree.get_children()[index])
            self.app.events.add_tier(
                self.actor,
                self.event_id,
                session_id,
                self.tier_name.get(),
                int(self.quota_entry.get()),
            )
            self.feedback.configure(text="票种已新增")
            self.refresh()
        except (DomainError, ValueError, IndexError) as exc:
            theme.show_error(self, exc)

    def _submit(self) -> None:
        try:
            self.app.events.submit_review(self.actor, self.event_id)
            self.feedback.configure(text="已提交审核，等待管理员处理")
            self.window.refresh_all()
            self.refresh()
        except DomainError as exc:
            theme.show_error(self, exc)


class RevisionDialog(tk.Toplevel):
    """已发布活动的简介修订。"""

    def __init__(self, parent: tk.Misc, window, event_id: int) -> None:
        super().__init__(parent)
        self.window = window
        self.app = window.app
        self.actor = window.actor
        self.event_id = event_id
        self.title("提交简介修订")
        self.geometry("560x420")
        self.transient(parent)
        form = ttk.Frame(self, padding=18)
        form.pack(fill="both", expand=True)
        form.columnconfigure(1, weight=1)
        detail = self.app.events.detail(event_id)
        revision = detail["public_revision"]
        self.title_entry = ttk.Entry(form)
        self.title_entry.insert(0, revision.title if revision else "")
        theme.add_field(form, 0, "活动标题", self.title_entry)
        self.description = theme.add_text(form, 1, "新简介", height=10)
        self.description.insert("1.0", revision.description if revision else "")
        ttk.Label(
            form,
            text="通过审核前，页面上继续展示原来的简介。",
            style="Muted.TLabel",
        ).grid(row=2, column=1, sticky="w")
        buttons = ttk.Frame(form)
        buttons.grid(row=3, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(
            buttons, text="提交修订", style="Primary.TButton", command=self._submit
        ).pack(side="right", padx=8)

    def _submit(self) -> None:
        try:
            self.app.events.propose_revision(
                self.actor,
                self.event_id,
                self.title_entry.get(),
                self.description.get("1.0", "end").strip(),
            )
            self.destroy()
            self.window.refresh_all()
        except DomainError as exc:
            theme.show_error(self, exc)


class ReasonDialog(tk.Toplevel):
    """收集撤回、驳回、取消等活动原因。"""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        prompt: str,
        on_submit,
    ) -> None:
        super().__init__(parent)
        self.on_submit = on_submit
        self.title(title)
        self.geometry("480x260")
        self.transient(parent)
        frame = ttk.Frame(self, padding=18)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=prompt, wraplength=420).pack(anchor="w")
        self.text = tk.Text(frame, height=5, wrap="word", font=theme.FONT_NORMAL)
        self.text.pack(fill="both", expand=True, pady=8)
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(
            buttons, text="确认", style="Primary.TButton", command=self._submit
        ).pack(side="right", padx=8)

    def _submit(self) -> None:
        reason = self.text.get("1.0", "end").strip()
        if not reason:
            theme.info(self, "请填写原因")
            return
        try:
            self.on_submit(reason)
        except DomainError as exc:
            theme.show_error(self, exc)
            return
        self.destroy()
