"""桌面主窗口与登录页。"""

from __future__ import annotations

import tkinter as tk
from contextlib import suppress
from tkinter import ttk

from xianchangtong.application import Application
from xianchangtong.domain.clock import format_display
from xianchangtong.domain.errors import DomainError
from xianchangtong.domain.models import Actor
from xianchangtong.gui import theme
from xianchangtong.gui.pages import (
    AuditPage,
    BrowsePage,
    GatePage,
    MinePage,
    NoticePage,
    OrganizerPage,
    ReviewPage,
    StatsPage,
)

DEMO_ACCOUNTS = (
    ("参与者", "alice / pass1234"),
    ("组织者", "org001 / org12345"),
    ("检票员", "gate01 / gate1234"),
    ("管理员", "admin / admin123"),
)


class LoginView(ttk.Frame):
    """登录与注册。"""

    def __init__(self, parent: tk.Misc, window: MainWindow) -> None:
        super().__init__(parent, padding=24)
        self.window = window
        self.app = window.app
        self.pack(fill="both", expand=True)

        banner = ttk.Frame(self, style="Card.TFrame", padding=18)
        banner.pack(fill="x")
        ttk.Label(
            banner, text="现场通 · 活动票务与报名系统", style="Title.TLabel"
        ).pack(anchor="w")
        ttk.Label(
            banner,
            text="登录后报名，凭电子票入场。游客也能浏览已发布的活动。",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(4, 0))

        columns = ttk.Frame(self)
        columns.pack(fill="both", expand=True, pady=(16, 0))
        columns.columnconfigure(0, weight=1)
        columns.columnconfigure(1, weight=1)

        login_card = ttk.LabelFrame(columns, text="登录", padding=14)
        login_card.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        ttk.Label(login_card, text="账号").grid(row=0, column=0, sticky="w")
        self.login_name = ttk.Entry(login_card, width=28)
        self.login_name.grid(row=1, column=0, sticky="ew", pady=(2, 8))
        ttk.Label(login_card, text="密码").grid(row=2, column=0, sticky="w")
        self.login_password = ttk.Entry(login_card, width=28, show="*")
        self.login_password.grid(row=3, column=0, sticky="ew", pady=(2, 8))
        self.login_password.bind("<Return>", lambda _event: self._login())
        ttk.Button(
            login_card, text="登录", style="Primary.TButton", command=self._login
        ).grid(row=4, column=0, sticky="w", pady=(6, 10))
        ttk.Label(
            login_card,
            text="\n".join(f"{role}：{account}" for role, account in DEMO_ACCOUNTS),
            style="Muted.TLabel",
        ).grid(row=5, column=0, sticky="w")

        register_card = ttk.LabelFrame(columns, text="注册参与者账号", padding=14)
        register_card.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        ttk.Label(register_card, text="账号（2-20 个字符）").grid(
            row=0, column=0, sticky="w"
        )
        self.register_name = ttk.Entry(register_card, width=28)
        self.register_name.grid(row=1, column=0, sticky="ew", pady=(2, 8))
        ttk.Label(register_card, text="密码（至少 6 位）").grid(
            row=2, column=0, sticky="w"
        )
        self.register_password = ttk.Entry(register_card, width=28, show="*")
        self.register_password.grid(row=3, column=0, sticky="ew", pady=(2, 8))
        ttk.Button(register_card, text="注册", command=self._register).grid(
            row=4, column=0, sticky="w", pady=(6, 10)
        )
        ttk.Label(
            register_card,
            text=(
                "注册只创建参与者身份，工作角色由管理员按活动或场次授予。\n"
                "注册成功后回到左侧登录。"
            ),
            style="Muted.TLabel",
        ).grid(row=5, column=0, sticky="w")

        self.feedback = ttk.Label(self, text="", style="Error.TLabel")
        self.feedback.pack(anchor="w", pady=(12, 0))

    def _login(self) -> None:
        try:
            token, actor = self.app.login(
                self.login_name.get(), self.login_password.get()
            )
        except DomainError as exc:
            self.feedback.configure(text=exc.reason)
            return
        self.window.open_workspace(token, actor)

    def _register(self) -> None:
        try:
            account = self.app.auth.register(
                self.register_name.get(), self.register_password.get()
            )
        except DomainError as exc:
            self.feedback.configure(text=exc.reason)
            return
        self.feedback.configure(
            text=f"注册成功：{account.code}，请用新账号登录", style="Ok.TLabel"
        )
        self.login_name.delete(0, "end")
        self.login_name.insert(0, account.nickname)


class MainWindow:
    """登录后的工作台。"""

    def __init__(self, root: tk.Tk, app: Application) -> None:
        self.root = root
        self.app = app
        self.actor: Actor | None = None
        self.token: str = ""
        self.pages: list[object] = []
        self.notebook: ttk.Notebook | None = None
        self.header_labels: list[ttk.Label] = []
        self.login_view: LoginView | None = None
        self.show_login()

    # ------------------------------------------------------------------
    # 页面切换
    # ------------------------------------------------------------------
    def show_login(self) -> None:
        """回到登录页。"""
        self._clear_root()
        self.actor = None
        self.pages = []
        self.login_view = LoginView(self.root, self)

    def open_workspace(self, token: str, actor: Actor) -> None:
        """登录成功后进入工作台。"""
        self.token = token
        self.actor = actor
        self._clear_root()
        self._build_workspace()

    def _clear_root(self) -> None:
        for child in self.root.winfo_children():
            child.destroy()

    def _visible_tabs(self) -> list[tuple[str, type]]:
        assert self.actor is not None
        actor = self.actor
        tabs: list[tuple[str, type]] = [
            ("活动查询", BrowsePage),
            ("我的报名", MinePage),
            ("站内通知", NoticePage),
        ]
        manages = bool(actor.organize_event_ids()) or actor.is_platform_admin
        if manages:
            tabs.append(("我的活动", OrganizerPage))
        if actor.is_platform_admin:
            tabs.append(("审核与授权", ReviewPage))
        if actor.gate_session_ids():
            tabs.append(("场次验票", GatePage))
        if manages:
            tabs.append(("统计与导出", StatsPage))
        if manages:
            tabs.append(("审计日志", AuditPage))
        return tabs

    def _build_workspace(self) -> None:
        assert self.actor is not None
        header = ttk.Frame(self.root, padding=(18, 12))
        header.pack(fill="x")
        ttk.Label(header, text="现场通", style="Title.TLabel").pack(side="left")
        ttk.Label(header, text="活动票务与报名系统", style="Muted.TLabel").pack(
            side="left", padx=(10, 0), pady=(8, 0)
        )

        self.user_label = ttk.Label(header, text="")
        self.user_label.pack(side="right", padx=(12, 0))
        ttk.Button(header, text="退出登录", command=self.logout).pack(side="right")
        ttk.Button(header, text="处理后台任务", command=self._manual_jobs).pack(
            side="right", padx=8
        )
        self.clock_label = ttk.Label(header, text="", style="Muted.TLabel")
        self.clock_label.pack(side="right", padx=12)

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=12, pady=(0, 6))
        self.pages = []
        for title, page_class in self._visible_tabs():
            page = page_class(self.notebook, self)
            self.notebook.add(page, text=title)
            self.pages.append(page)
        self.notebook.bind(
            "<<NotebookTabChanged>>", lambda _event: self._refresh_current()
        )

        self.status_var = tk.StringVar(value="就绪")
        status = ttk.Label(
            self.root,
            textvariable=self.status_var,
            style="Muted.TLabel",
            padding=(18, 4),
        )
        status.pack(fill="x")

        self._update_header()
        self._refresh_current()
        self.root.after(20000, self._tick)

    def _tick(self) -> None:
        if self.actor is None:
            return
        self._update_header()
        self.root.after(20000, self._tick)

    def _update_header(self) -> None:
        if self.actor is None:
            return
        roles = " / ".join(self.actor.role_labels) or "参与者"
        self.user_label.configure(
            text=f"{self.actor.account.nickname}（{self.actor.account.code}）· {roles}"
        )
        if hasattr(self, "clock_label"):
            self.clock_label.configure(
                text=f"服务端时间 {format_display(self.app.clock.now())}"
            )

    # ------------------------------------------------------------------
    # 公共操作
    # ------------------------------------------------------------------
    def refresh_all(self) -> None:
        """刷新全部页面与顶部信息。"""
        self.run_jobs()
        for page in self.pages:
            try:
                page.refresh()  # type: ignore[attr-defined]
            except DomainError as exc:
                self.status_var.set(f"刷新失败：{exc.reason}")
        self._update_header()

    def _refresh_current(self) -> None:
        if not self.pages or self.notebook is None:
            return
        index = self.notebook.index(self.notebook.select())
        page = self.pages[index]
        try:
            page.refresh()  # type: ignore[attr-defined]
        except DomainError as exc:
            self.status_var.set(f"刷新失败：{exc.reason}")
        self._update_header()

    def run_jobs(self) -> None:
        """执行到期后台任务，界面每次写操作后都会调用。"""
        try:
            result = self.app.scheduler.run_due()
        except Exception as exc:  # noqa: BLE001 - 后台任务失败不应打断界面
            self.status_var.set(f"后台任务异常：{exc}")
            return
        if result["processed"] or result["retried"]:
            self.status_var.set(
                f"后台任务：处理 {result['processed']} 个，重试 {result['retried']} 个"
            )

    def _manual_jobs(self) -> None:
        self.run_jobs()
        self.refresh_all()
        theme.info(self.root, "已处理到期的后台任务")

    def logout(self) -> None:
        """退出并撤销服务端会话。"""
        if self.token:
            with suppress(DomainError):
                self.app.auth.logout(self.token)
        self.token = ""
        self.show_login()


def launch(app: Application) -> None:
    """启动桌面界面。"""
    root = tk.Tk()
    root.title("现场通 · 活动票务与报名系统")
    root.geometry("1180x780")
    root.minsize(1024, 700)
    theme.setup_style(root)
    MainWindow(root, app)

    def on_close() -> None:
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()
