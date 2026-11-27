"""时间来源与时间格式。

业务代码不直接调用 ``datetime.now()``，而是依赖注入的时钟，测试里换
成 :class:`FixedClock` 就能复现截止、递补、缺席这些与时间有关的分支。
数据库统一保存本地时间的 ISO 8601 字符串（精确到秒），既能直接按字符串
排序，也方便人读。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Protocol

ISO_FORMAT = "%Y-%m-%dT%H:%M:%S"


def to_iso(moment: datetime) -> str:
    """把时间转成数据库保存的字符串。"""
    return moment.replace(microsecond=0).strftime(ISO_FORMAT)


def parse_iso(text: str) -> datetime:
    """把数据库字符串还原成时间。"""
    return datetime.strptime(text, ISO_FORMAT)


def format_display(moment: datetime | None) -> str:
    """界面展示用的时间格式，空值返回短横线。"""
    if moment is None:
        return "-"
    return moment.strftime("%Y-%m-%d %H:%M")


class Clock(Protocol):
    """时钟接口。"""

    def now(self) -> datetime:
        """返回当前时间。"""


class SystemClock:
    """真实时钟。"""

    def now(self) -> datetime:
        """返回系统当前本地时间。"""
        return datetime.now().replace(microsecond=0)


class FixedClock:
    """测试用时钟，可以手工推进。"""

    def __init__(self, start: datetime) -> None:
        self._current = start.replace(microsecond=0)

    def now(self) -> datetime:
        """返回被固定的当前时间。"""
        return self._current

    def advance(self, **kwargs: float) -> None:
        """按关键字参数推进时间，例如 ``advance(minutes=30)``。"""
        self._current += timedelta(**kwargs)

    def set(self, moment: datetime) -> None:
        """直接把时间设置到指定值。"""
        self._current = moment.replace(microsecond=0)
