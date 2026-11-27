"""程序入口。

用法::

    python run.py                # 打开桌面界面（默认使用 data/xianchangtong.db）
    python run.py --demo         # 在临时数据库里跑完整业务演示
    python run.py --seed         # 重建演示数据后打开界面
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
SRC = PROJECT_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from xianchangtong.application import Application  # noqa: E402
from xianchangtong.demo import run_demo  # noqa: E402
from xianchangtong.seed import seed_database  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    """命令行参数。"""
    parser = argparse.ArgumentParser(description="现场通 · 活动票务与报名系统")
    parser.add_argument("--demo", action="store_true", help="运行可复现的业务演示")
    parser.add_argument("--seed", action="store_true", help="写入演示数据后启动界面")
    parser.add_argument(
        "--db",
        default=str(PROJECT_ROOT / "data" / "xianchangtong.db"),
        help="数据库文件路径",
    )
    return parser


def main() -> int:
    """程序主函数。"""
    args = build_parser().parse_args()
    if args.demo:
        run_demo()
        return 0
    db_path = Path(args.db)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    app = Application(str(db_path))
    if args.seed or app.db.scalar("SELECT COUNT(*) FROM accounts") == 0:
        seed_database(app)
    try:
        from xianchangtong.gui.app import launch

        launch(app)
    finally:
        app.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
