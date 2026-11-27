"""电子票签发与在线验票。

票码是服务端随机生成的一次性不透明串，跟报名编号没有推导关系。验票以
“首次验票事实”为准：同一张票重复扫描只返回第一次的时间，不会把入场时间
越刷越晚。
"""

from __future__ import annotations

import secrets
from datetime import timedelta

from xianchangtong.domain.clock import Clock, format_display
from xianchangtong.domain.enums import (
    AuditResult,
    CheckInKind,
    EnrollmentStatus,
    EventStatus,
    TicketStatus,
)
from xianchangtong.domain.errors import (
    NotFound,
    PermissionDenied,
    StateConflict,
)
from xianchangtong.domain.models import Actor, Ticket
from xianchangtong.infra.database import Database
from xianchangtong.infra.repositories import (
    CheckInRepository,
    EnrollmentRepository,
    EventRepository,
    EventSessionRepository,
    TicketRepository,
)
from xianchangtong.services.audit import AuditService
from xianchangtong.services.permissions import ensure_scanner

CHECKIN_LEAD = timedelta(minutes=30)
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def generate_ticket_code() -> str:
    """生成形如 ``OCTM-9A4B-2C6D`` 的不透明票码。"""
    groups = [
        "".join(secrets.choice(CODE_ALPHABET) for _ in range(4)) for _ in range(3)
    ]
    return "OCTM-" + "-".join(groups)


def normalize_code(raw: str) -> str:
    """统一票码输入，去掉空格并转大写。"""
    return raw.strip().replace(" ", "").upper()


class TicketingService:
    """出票与核验。"""

    def __init__(self, db: Database, clock: Clock, audit: AuditService) -> None:
        self.db = db
        self.clock = clock
        self.audit = audit
        self.tickets = TicketRepository(db)
        self.checkins = CheckInRepository(db)
        self.enrollments = EnrollmentRepository(db)
        self.sessions = EventSessionRepository(db)
        self.events = EventRepository(db)

    def issue_ticket_locked(self, enrollment_id: int, now) -> Ticket:
        """在调用方事务内签发唯一票码。"""
        for _ in range(5):
            code = generate_ticket_code()
            if self.tickets.by_code(code) is None:
                return self.tickets.create(enrollment_id, code, now)
        raise StateConflict("票码生成冲突，请重试")

    def check_in(
        self, actor: Actor, session_id: int, raw_code: str
    ) -> dict[str, object]:
        """按票码验票，返回接受、重复或拒绝。

        授权不足属于硬失败，抛异常并在抛之前记一条拒绝审计；票码无效、
        跨场次、已失效属于可预期的业务拒绝，作为结果返回给检票台展示。
        """
        session = self.sessions.by_id(session_id)
        if session is None:
            raise NotFound("场次不存在")
        try:
            ensure_scanner(actor, session)
        except PermissionDenied as exc:
            self.audit.record_now(
                actor_id=actor.account_id,
                action="CHECKIN",
                target_type="session",
                target_id=session.id,
                result=AuditResult.DENIED,
                reason="无该场次检票权限",
                event_id=session.event_id,
            )
            raise exc
        now = self.clock.now()
        if now < session.starts_at - CHECKIN_LEAD:
            raise StateConflict("核验尚未开始，需在开场前 30 分钟内验票")
        if now > session.ends_at:
            raise StateConflict("场次已结束，停止验票")
        code = normalize_code(raw_code)
        if not code:
            raise StateConflict("请输入票码")
        ticket = self.tickets.by_code(code)
        if ticket is None:
            return self._reject(actor, session, None, "票码不存在", code)
        if ticket.status is TicketStatus.VOID:
            return self._reject(
                actor, session, ticket.enrollment_id, "票码已失效", code
            )
        enrollment = self.enrollments.by_id(ticket.enrollment_id)
        if enrollment is None:
            return self._reject(actor, session, None, "报名记录不存在", code)
        if enrollment.session_id != session.id:
            return self._reject(actor, session, enrollment.id, "票码不属于本场次", code)
        existing = self.checkins.by_enrollment(enrollment.id)
        if existing is not None or enrollment.status is EnrollmentStatus.CHECKED_IN:
            moment = existing.checked_in_at if existing else now
            self.audit.write(
                actor_id=actor.account_id,
                action="CHECKIN",
                target_type="enrollment",
                target_id=enrollment.id,
                result=AuditResult.SUCCESS,
                reason="重复扫描，保留首次验票时间",
                state_change="验票时间不变",
                event_id=session.event_id,
            )
            return {
                "kind": CheckInKind.REPEATED.value,
                "message": f"重复扫描，首次验票时间 {format_display(moment)}",
                "checked_in_at": moment,
                "enrollment_code": enrollment.code,
            }
        if enrollment.status is not EnrollmentStatus.CONFIRMED:
            return self._reject(
                actor, session, enrollment.id, "报名状态不允许入场", code
            )
        with self.db.transaction():
            fresh = self.enrollments.by_id(enrollment.id)
            assert fresh is not None
            if fresh.status is not EnrollmentStatus.CONFIRMED:
                return {
                    "kind": CheckInKind.REJECTED.value,
                    "message": "报名状态已变化，请重试",
                    "checked_in_at": None,
                    "enrollment_code": fresh.code,
                }
            checkin = self.checkins.create(fresh.id, actor.account_id, now)
            self.enrollments.update_status(
                fresh.id, EnrollmentStatus.CHECKED_IN, None, now
            )
            self.tickets.set_status(ticket.id, TicketStatus.USED)
            self.audit.write(
                actor_id=actor.account_id,
                action="CHECKIN",
                target_type="enrollment",
                target_id=fresh.id,
                result=AuditResult.SUCCESS,
                state_change="已确认 → 已验票",
                event_id=session.event_id,
            )
        return {
            "kind": CheckInKind.ACCEPTED.value,
            "message": "验票成功",
            "checked_in_at": checkin.checked_in_at,
            "enrollment_code": enrollment.code,
        }

    def _reject(
        self,
        actor: Actor,
        session,
        enrollment_id: int | None,
        reason: str,
        code: str,
    ) -> dict[str, object]:
        """记录失败审计并返回拒绝结果。"""
        self.audit.record_now(
            actor_id=actor.account_id,
            action="CHECKIN",
            target_type="enrollment" if enrollment_id else "session",
            target_id=enrollment_id or session.id,
            result=AuditResult.FAILED,
            reason=f"{reason}（票码 {code[:4]}****）",
            event_id=session.event_id,
        )
        return {
            "kind": CheckInKind.REJECTED.value,
            "message": reason,
            "checked_in_at": None,
            "enrollment_code": None,
        }

    def sessions_for_scanner(self, actor: Actor) -> list[dict[str, object]]:
        """检票员被授权的场次，附带到场统计。"""
        session_ids = actor.gate_session_ids()
        items: list[dict[str, object]] = []
        for session_id in sorted(session_ids):
            session = self.sessions.by_id(session_id)
            if session is None:
                continue
            event = self.events.by_id(session.event_id)
            items.append(
                {
                    "id": session.id,
                    "event_id": session.event_id,
                    "event_code": event.code if event else "-",
                    "venue": session.venue,
                    "starts_at": session.starts_at,
                    "ends_at": session.ends_at,
                    "event_status": event.status.value if event else "",
                    "event_status_label": (event.status.label if event else "未知"),
                    "confirmed": self._count(session.id, EnrollmentStatus.CONFIRMED),
                    "checked_in": self._count(session.id, EnrollmentStatus.CHECKED_IN),
                }
            )
        return items

    def _count(self, session_id: int, status: EnrollmentStatus) -> int:
        """统计某场次某状态的人数。"""
        value = self.db.scalar(
            "SELECT COUNT(*) FROM enrollments WHERE session_id = ? AND status = ?",
            (session_id, status.value),
        )
        return int(value or 0)

    def session_gate_summary(self, session_id: int) -> dict[str, int]:
        """检票台顶部的到场概览。"""
        session = self.sessions.by_id(session_id)
        if session is None:
            raise NotFound("场次不存在")
        return {
            "confirmed": self._count(session.id, EnrollmentStatus.CONFIRMED),
            "checked_in": self._count(session.id, EnrollmentStatus.CHECKED_IN),
            "absent": self._count(session.id, EnrollmentStatus.ABSENT),
        }

    def is_published(self, event_id: int) -> bool:
        """活动是否处于已发布状态，检票台用来提前提示。"""
        event = self.events.by_id(event_id)
        return event is not None and event.status is EventStatus.PUBLISHED
