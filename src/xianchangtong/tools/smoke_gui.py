"""界面冒烟脚本。

在没有手工点击的情况下依次登录不同角色、切换每个页签并检查表格是否能
正常加载；加上 ``--shots`` 还会把每个页签截图保存下来，供实验报告使用。
"""

from __future__ import annotations

import argparse
import tempfile
import time
import tkinter as tk
from pathlib import Path

from xianchangtong.application import Application
from xianchangtong.gui import theme
from xianchangtong.gui.app import MainWindow
from xianchangtong.seed import seed_database


def _capture(root: tk.Tk, target: Path) -> None:
    """截取当前窗口。

    Windows 的显示缩放会让 Tk 的逻辑坐标与 ``ImageGrab`` 的物理像素相差
    一个比例，这里用屏幕宽度的比值换算后再裁剪。截图前把窗口置顶并等待
    重绘，避免抓到底下的桌面。
    """
    from PIL import ImageGrab

    root.update_idletasks()
    root.update()
    root.lift()
    root.attributes("-topmost", True)
    root.update()
    time.sleep(0.2)
    screen = ImageGrab.grab()
    scale_x = screen.size[0] / root.winfo_screenwidth()
    scale_y = screen.size[1] / root.winfo_screenheight()
    x = round(root.winfo_rootx() * scale_x)
    y = round(root.winfo_rooty() * scale_y)
    width = round(root.winfo_width() * scale_x)
    height = round(root.winfo_height() * scale_y)
    image = screen.crop((x, y, x + width, y + height))
    image.save(target)
    root.attributes("-topmost", False)


def run(shots_dir: Path | None) -> None:
    """跑一遍所有角色的页签。"""
    with tempfile.TemporaryDirectory() as tmp:
        app = Application(str(Path(tmp) / "gui.db"))
        seed_database(app)
        root = tk.Tk()
        root.geometry("1180x780")
        root.update()
        theme.setup_style(root)
        window = MainWindow(root, app)
        root.update()
        if shots_dir is not None:
            shots_dir.mkdir(parents=True, exist_ok=True)
            _capture(root, shots_dir / "00-登录.png")
        for role, password in (
            ("alice", "pass1234"),
            ("org001", "org12345"),
            ("gate01", "gate1234"),
            ("admin", "admin123"),
        ):
            token, actor = app.login(role, password)
            window.open_workspace(token, actor)
            root.update()
            print(f"[{role}] 页签：", end="")
            for index in range(len(window.pages)):
                notebook = window.notebook
                assert notebook is not None
                notebook.select(index)
                root.update()
                page = window.pages[index]
                rows = ""
                if hasattr(page, "tree"):
                    rows = f"（{len(page.tree.get_children())} 行）"
                title = notebook.tab(index, "text")
                print(f"{title}{rows} ", end="")
                if shots_dir is not None:
                    _capture(root, shots_dir / f"{role}-{index:02d}-{title}.png")
            print()
            window.logout()
            root.update()
        root.destroy()
        app.close()


def main() -> int:
    """解析参数并执行。"""
    parser = argparse.ArgumentParser(description="界面冒烟检查")
    parser.add_argument("--shots", default="", help="截图输出目录")
    args = parser.parse_args()
    target = Path(args.shots) if args.shots else None
    run(target)
    print("界面冒烟检查通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
