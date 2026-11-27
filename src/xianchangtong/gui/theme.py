"""界面公共部件与样式。

界面不追求花哨，重点是让当前状态和下一步操作出现在最显眼的位置。这里
集中放字体、表格和输入行的小工具，页面代码只描述业务字段。
"""

from __future__ import annotations

import tkinter as tk
from contextlib import suppress
from datetime import datetime
from tkinter import messagebox, ttk

from xianchangtong.domain.errors import DomainError

FONT_FAMILY = "Microsoft YaHei UI"
FONT_NORMAL = (FONT_FAMILY, 10)
FONT_SMALL = (FONT_FAMILY, 9)
FONT_TITLE = (FONT_FAMILY, 20, "bold")
FONT_SECTION = (FONT_FAMILY, 12, "bold")

COLOR_BG = "#F3F6FA"
COLOR_CARD = "#FFFFFF"
COLOR_PRIMARY = "#2B5F8A"
COLOR_MUTED = "#6B7A88"
COLOR_OK = "#1F6F43"
COLOR_WARN = "#9A5B00"
COLOR_ERROR = "#A3282A"


def setup_style(root: tk.Tk) -> None:
    """统一字体、行高与配色。"""
    root.configure(bg=COLOR_BG)
    style = ttk.Style(root)
    with suppress(tk.TclError):
        style.theme_use("clam")
    style.configure(".", font=FONT_NORMAL, background=COLOR_BG)
    style.configure("TFrame", background=COLOR_BG)
    style.configure("TLabel", background=COLOR_BG)
    style.configure("Card.TFrame", background=COLOR_CARD, relief="solid", borderwidth=1)
    style.configure("Title.TLabel", font=FONT_TITLE, foreground=COLOR_PRIMARY)
    style.configure("Section.TLabel", font=FONT_SECTION, foreground=COLOR_PRIMARY)
    style.configure("Muted.TLabel", foreground=COLOR_MUTED, font=FONT_SMALL)
    style.configure("Ok.TLabel", foreground=COLOR_OK)
    style.configure("Warn.TLabel", foreground=COLOR_WARN)
    style.configure("Error.TLabel", foreground=COLOR_ERROR)
    style.configure("TButton", padding=(10, 4))
    style.configure("Primary.TButton", foreground="#FFFFFF", background=COLOR_PRIMARY)
    style.map(
        "Primary.TButton",
        background=[("active", "#1F4A6E"), ("disabled", "#9AAAB8")],
    )
    style.configure("Treeview", rowheight=24, fieldbackground=COLOR_CARD)
    style.configure("Treeview.Heading", font=(FONT_FAMILY, 9, "bold"))


def make_table(
    parent: ttk.Frame,
    columns: tuple[tuple[str, str, int], ...],
    height: int = 8,
) -> tuple[ttk.Frame, ttk.Treeview]:
    """创建带滚动条的表格。``columns`` 为 (键, 标题, 宽度)。"""
    frame = ttk.Frame(parent)
    frame.pack(fill="both", expand=True)
    keys = [item[0] for item in columns]
    tree = ttk.Treeview(
        frame, columns=keys, show="headings", height=height, selectmode="browse"
    )
    for key, label, width in columns:
        tree.heading(key, text=label)
        tree.column(key, width=width, anchor="w", stretch=True)
    scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    tree.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")
    return frame, tree


def add_field(parent: ttk.Frame, row: int, label: str, widget: tk.Widget) -> None:
    """在网格里放一行“标签 + 输入控件”。"""
    ttk.Label(parent, text=label).grid(
        row=row, column=0, sticky="e", padx=(0, 6), pady=3
    )
    widget.grid(row=row, column=1, sticky="ew", pady=3)


def add_text(parent: ttk.Frame, row: int, label: str, height: int = 4) -> tk.Text:
    """放置多行文本框。"""
    ttk.Label(parent, text=label).grid(
        row=row, column=0, sticky="ne", padx=(0, 6), pady=3
    )
    text = tk.Text(parent, height=height, width=44, wrap="word", font=FONT_NORMAL)
    text.grid(row=row, column=1, sticky="ew", pady=3)
    return text


def clear_tree(tree: ttk.Treeview) -> None:
    """清空表格。"""
    for item in tree.get_children():
        tree.delete(item)


def show_error(parent: tk.Misc, error: Exception) -> None:
    """统一显示业务错误；非业务异常也兜底提示，避免界面卡死。"""
    if isinstance(error, DomainError):
        messagebox.showwarning("操作未完成", error.reason, parent=parent)
    else:
        messagebox.showerror(
            "程序错误", f"{type(error).__name__}: {error}", parent=parent
        )


def parse_datetime(text: str, label: str) -> datetime:
    """解析 ``YYYY-MM-DD HH:MM``，失败时抛出带字段名的提示。"""
    clean = text.strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(clean, fmt)
        except ValueError:
            continue
    raise ValueError(f"{label} 格式应为 YYYY-MM-DD HH:MM")


def confirmation(parent: tk.Misc, title: str, message: str) -> bool:
    """确认对话框。"""
    return bool(messagebox.askyesno(title, message, parent=parent))


def info(parent: tk.Misc, message: str) -> None:
    """信息提示。"""
    messagebox.showinfo("提示", message, parent=parent)
