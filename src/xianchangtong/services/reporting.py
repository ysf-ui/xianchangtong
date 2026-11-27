"""统计与名单导出。

到场率的分母是“应到人数”，不是场次容量：没有分配出去的票种配额本来就没有
对应的人。名单固定九列，联系方式、真实姓名和完整票码都不导出；以等号、
加号、减号、@ 开头的单元格会被转义，避免被表格软件当成公式执行。
"""

from __future__ import annotations

import csv
import io

from xianchangtong.domain.clock import Clock, format_display, parse_iso
from xianchangtong.domain.enums import AuditResult, EnrollmentStatus
from xianchangtong.domain.errors import NotFound, PermissionDenied
from xianchangtong.domain.models import Actor
from xianchangtong.infra.database import Database
from xianchangtong.infra.repositories import (
    EnrollmentRepository,
    EventRepository,
    EventSessionRepository,
    TierRepository,
)
from xianchangtong.services.audit import AuditService
from xianchangtong.services.permissions import ensure_event_manager

CSV_COLUMNS = (
    "报名编号",
    "参与者编号",
    "活动编号",
    "场次编号",
    "票种名称",
    "报名时间",
    "报名状态",
    "首次验票时间",
    "名额占用",
)
DANGEROUS_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def escape_cell(value: object) -> str:
    """把可能被表格软件当成公式的单元格转义。"""
    text = "" if value is None else str(value)
    if text.startswith(DANGEROUS_PREFIXES):
        return "'" + text
    return text


class ReportingService:
    """场次容量统计、名单预览与 CSV 导出。"""

    def __init__(self, db: Database, clock: Clock, audit: AuditService) -> None:
        self.db = db
        self.clock = clock
        self.audit = audit
        self.events = EventRepository(db)
        self.sessions = EventSessionRepository(db)
        self.tiers = TierRepository(db)
        self.enrollments = EnrollmentRepository(db)

    def sessions_for_stats(self, actor: Actor) -> list[dict[str, object]]:
        """列出当前账号能统计的场次。"""
        views = self.sessions.list_view(
            None if actor.is_platform_admin else actor.account_id
        )
        return views

    def session_stats(self, actor: Actor, session_id: int) -> dict[str, object]:
        """整理一个场次的容量、状态分布与到场率。"""
        session = self._authorized_session(actor, session_id)
        tiers = self.tiers.view(session.id)
        counts = self.enrollments.status_counts(session.id)
        now = self.clock.now()
        confirmed = counts.get(EnrollmentStatus.CONFIRMED.value, 0)
        checked_in = counts.get(EnrollmentStatus.CHECKED_IN.value, 0)
        absent = counts.get(EnrollmentStatus.ABSENT.value, 0)
        waitlisted = counts.get(EnrollmentStatus.WAITLISTED.value, 0)
        withdrawn = counts.get(EnrollmentStatus.WITHDRAWN.value, 0)
        canceled = counts.get(EnrollmentStatus.CANCELED.value, 0)
        allocated = sum(int(tier["quota"]) for tier in tiers)
        should_attend = confirmed + checked_in + absent
        ended = now > session.ends_at
        rate = None
        if ended and should_attend:
            rate = checked_in / should_attend
        return {
            "session": session,
            "capacity": session.capacity,
            "allocated": allocated,
            "unallocated": session.capacity - allocated,
            "confirmed": confirmed,
            "checked_in": checked_in,
            "absent": absent,
            "waitlisted": waitlisted,
            "withdrawn": withdrawn,
            "canceled": canceled,
            "should_attend": should_attend,
            "ended": ended,
            "attendance_rate": rate,
            "attendance_text": (
                f"{rate * 100:.0f}%" if rate is not None else "场次未结束"
            ),
            "tiers": tiers,
        }

    def preview(
        self, actor: Actor, session_id: int, limit: int = 20
    ) -> list[dict[str, object]]:
        """名单预览，按报名时间排序。"""
        session = self._authorized_session(actor, session_id)
        rows = self.enrollments.list_by_session(session.id)
        return rows[:limit]

    def export_csv(self, actor: Actor, session_id: int) -> dict[str, object]:
        """生成固定九列的 UTF-8 CSV，并记录导出审计。"""
        session = self._authorized_session(actor, session_id)
        event = self.events.by_id(session.event_id)
        if event is None:
            raise NotFound("活动不存在")
        rows = self.enrollments.list_by_session(session.id)
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\r\n")
        writer.writerow(CSV_COLUMNS)
        for row in rows:
            status = EnrollmentStatus(str(row["status"]))
            writer.writerow(
                [
                    escape_cell(row["code"]),
                    escape_cell(row["account_code"]),
                    escape_cell(event.code),
                    escape_cell(session.id),
                    escape_cell(row["tier_name"]),
                    escape_cell(format_display(parse_iso(row["created_at"]))),
                    escape_cell(status.label),
                    escape_cell(
                        format_display(parse_iso(row["checked_in_at"]))
                        if row.get("checked_in_at")
                        else ""
                    ),
                    escape_cell("是" if status.occupies_quota else "否"),
                ]
            )
        text = buffer.getvalue()
        now = self.clock.now()
        with self.db.transaction():
            self.audit.write(
                actor_id=actor.account_id,
                action="ENROLL_EXPORT",
                target_type="session",
                target_id=session.id,
                result=AuditResult.SUCCESS,
                state_change=f"导出 {len(rows)} 条名单",
                event_id=session.event_id,
            )
        filename = f"名单_{event.code}_场次{session.sequence_no}_{now:%Y%m%d%H%M}.csv"
        return {
            "filename": filename,
            "text": text,
            "content": text.encode("utf-8-sig"),
            "row_count": len(rows),
        }

    def _authorized_session(self, actor: Actor, session_id: int):
        """取场次并校验该账号可以查看名单与统计。"""
        session = self.sessions.by_id(session_id)
        if session is None:
            raise NotFound("场次不存在")
        event = self.events.by_id(session.event_id)
        if event is None:
            raise NotFound("活动不存在")
        try:
            ensure_event_manager(actor, event)
        except PermissionDenied:
            self.audit.record_now(
                actor_id=actor.account_id,
                action="SESSION_STATS",
                target_type="session",
                target_id=session.id,
                result=AuditResult.DENIED,
                reason="越权查看统计",
                event_id=session.event_id,
            )
            raise
        return session
