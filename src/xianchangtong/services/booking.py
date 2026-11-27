"""报名、候补、撤回与后台递补。

名额相关的判断全部在事务内重新读取：先锁写事务，再查报名窗口、活动状态、
队首和余量。这样即使两个人同时点“报名”，也只会有一个拿到最后一个名额。
"""

from __future__ import annotations

from datetime import datetime

from xianchangtong.domain.clock import Clock, format_display, parse_iso, to_iso
from xianchangtong.domain.enums import (
    AuditResult,
    EnrollmentStatus,
    EventStatus,
    JobType,
    NoticeKind,
    TicketStatus,
)
from xianchangtong.domain.errors import (
    CapacityExceeded,
    DeadlinePassed,
    NotFound,
    PermissionDenied,
    StateConflict,
    ValidationError,
)
from xianchangtong.domain.models import Actor, Enrollment, EventSession, Tier
from xianchangtong.infra.database import Database
from xianchangtong.infra.repositories import (
    EnrollmentRepository,
    EventRepository,
    EventSessionRepository,
    JobRepository,
    RevisionRepository,
    TicketRepository,
    TierRepository,
)
from xianchangtong.services.audit import AuditService
from xianchangtong.services.common import RequestLedger
from xianchangtong.services.ticketing import TicketingService

MAX_PROMOTIONS_PER_JOB = 50


class BookingService:
    """参与者的报名与撤回，以及后台执行的递补和到期清理。"""

    def __init__(
        self,
        db: Database,
        clock: Clock,
        audit: AuditService,
        ledger: RequestLedger,
        ticketing: TicketingService,
    ) -> None:
        self.db = db
        self.clock = clock
        self.audit = audit
        self.ledger = ledger
        self.ticketing = ticketing
        self.enrollments = EnrollmentRepository(db)
        self.sessions = EventSessionRepository(db)
        self.events = EventRepository(db)
        self.tiers = TierRepository(db)
        self.revisions = RevisionRepository(db)
        self.jobs = JobRepository(db)
        self.tickets = TicketRepository(db)

    # ------------------------------------------------------------------
    # 报名与撤回
    # ------------------------------------------------------------------
    def enroll(
        self,
        actor: Actor,
        session_id: int,
        tier_id: int,
        request_id: str,
        allow_waitlist: bool = False,
    ) -> dict[str, object]:
        """报名；满额且明确选择候补时进入队列。

        幂等：同标识、同参数重放直接返回第一次的结果；参数不同则拒绝。
        """
        if not request_id.strip():
            raise ValidationError("缺少请求标识")
        payload = {
            "session_id": session_id,
            "tier_id": tier_id,
            "allow_waitlist": allow_waitlist,
        }
        replay = self.ledger.replay(request_id, "ENROLL", actor.account_id, payload)
        if replay is not None:
            return replay
        session = self._session(session_id)
        tier = self._tier(tier_id)
        if tier.session_id != session.id:
            raise ValidationError("票种必须属于报名场次")
        event = self.events.by_id(session.event_id)
        if event is None:
            raise NotFound("活动不存在")
        now = self.clock.now()
        self._ensure_open(event.status, session, now)
        active = self.enrollments.active_for(actor.account_id, session.id)
        if active is not None:
            raise StateConflict("同一场次已有有效报名，请先撤回后再申请")
        revision = (
            self.revisions.by_id(event.public_revision_id)
            if event.public_revision_id
            else None
        )
        title = revision.title if revision else event.code
        with self.db.transaction():
            replay = self.ledger.replay(request_id, "ENROLL", actor.account_id, payload)
            if replay is not None:
                return replay
            self._ensure_open(event.status, session, now)
            if self.enrollments.active_for(actor.account_id, session.id) is not None:
                raise StateConflict("同一场次已有有效报名")
            head = self.enrollments.waitlist_head(tier.id)
            occupancy = self.tiers.occupancy(tier.id)
            if head is None and occupancy < tier.quota:
                result = self._confirm_new(
                    actor, event.id, session, tier, title, request_id, payload, now
                )
            elif allow_waitlist:
                result = self._join_waitlist(
                    actor, event.id, session, tier, title, request_id, payload, now
                )
            else:
                raise CapacityExceeded("该票种已满额，可加入候补")
        return result

    def _confirm_new(
        self,
        actor: Actor,
        event_id: int,
        session: EventSession,
        tier: Tier,
        title: str,
        request_id: str,
        payload: dict[str, object],
        now: datetime,
    ) -> dict[str, object]:
        """新增一条已确认报名并出票。"""
        enrollment = self.enrollments.create(
            account_id=actor.account_id,
            event_id=event_id,
            session_id=session.id,
            tier_id=tier.id,
            status=EnrollmentStatus.CONFIRMED,
            queue_number=None,
            title_snapshot=title,
            tier_snapshot=tier.name,
            now=now,
        )
        ticket = self.ticketing.issue_ticket_locked(enrollment.id, now)
        self.audit.write(
            actor_id=actor.account_id,
            action="ENROLL_CONFIRM",
            target_type="enrollment",
            target_id=enrollment.id,
            result=AuditResult.SUCCESS,
            state_change="新建 → 已确认，占配额并出票",
            event_id=event_id,
            request_id=request_id,
        )
        self.jobs.create(
            job_type=JobType.DELIVER_NOTICE,
            business_ref=enrollment.id,
            event_id=event_id,
            run_at=now,
            now=now,
            payload={"kind": NoticeKind.CONFIRMED.value, "session_id": session.id},
        )
        result: dict[str, object] = {
            "kind": "CONFIRMED",
            "enrollment_id": enrollment.id,
            "enrollment_code": enrollment.code,
            "ticket_code": ticket.opaque_code,
            "queue_number": None,
            "created_at": to_iso(enrollment.created_at),
        }
        self.ledger.remember(
            request_id, "ENROLL", actor.account_id, payload, result, now
        )
        return result

    def _join_waitlist(
        self,
        actor: Actor,
        event_id: int,
        session: EventSession,
        tier: Tier,
        title: str,
        request_id: str,
        payload: dict[str, object],
        now: datetime,
    ) -> dict[str, object]:
        """新增一条候补报名，队号在同票种内自增。"""
        queue_number = self.tiers.allocate_queue_number(tier.id)
        enrollment = self.enrollments.create(
            account_id=actor.account_id,
            event_id=event_id,
            session_id=session.id,
            tier_id=tier.id,
            status=EnrollmentStatus.WAITLISTED,
            queue_number=queue_number,
            title_snapshot=title,
            tier_snapshot=tier.name,
            now=now,
        )
        position = self.enrollments.queue_position(enrollment)
        self.audit.write(
            actor_id=actor.account_id,
            action="ENROLL_WAITLIST",
            target_type="enrollment",
            target_id=enrollment.id,
            result=AuditResult.SUCCESS,
            state_change=f"新建 → 候补中，队号 {queue_number}",
            event_id=event_id,
            request_id=request_id,
        )
        result: dict[str, object] = {
            "kind": "WAITLISTED",
            "enrollment_id": enrollment.id,
            "enrollment_code": enrollment.code,
            "ticket_code": None,
            "queue_number": queue_number,
            "position": position,
            "created_at": to_iso(enrollment.created_at),
        }
        self.ledger.remember(
            request_id, "ENROLL", actor.account_id, payload, result, now
        )
        return result

    def withdraw(
        self, actor: Actor, enrollment_id: int, reason: str, request_id: str
    ) -> dict[str, object]:
        """撤回本人报名；已确认的报名会释放名额并安排递补。"""
        if not reason.strip():
            raise ValidationError("请填写撤回原因")
        if not request_id.strip():
            raise ValidationError("缺少请求标识")
        payload = {"enrollment_id": enrollment_id, "reason": reason.strip()}
        replay = self.ledger.replay(request_id, "WITHDRAW", actor.account_id, payload)
        if replay is not None:
            return replay
        enrollment = self._enrollment(enrollment_id)
        if enrollment.account_id != actor.account_id:
            self.audit.record_now(
                actor_id=actor.account_id,
                action="ENROLL_WITHDRAW",
                target_type="enrollment",
                target_id=enrollment.id,
                result=AuditResult.DENIED,
                reason="尝试撤回他人报名",
                event_id=enrollment.event_id,
            )
            raise PermissionDenied("只能撤回自己的报名")
        session = self._session(enrollment.session_id)
        now = self.clock.now()
        if now > session.deadline:
            raise DeadlinePassed("报名已截止，不能撤回")
        if enrollment.status not in (
            EnrollmentStatus.CONFIRMED,
            EnrollmentStatus.WAITLISTED,
        ):
            raise StateConflict("当前状态不允许撤回")
        with self.db.transaction():
            replay = self.ledger.replay(
                request_id, "WITHDRAW", actor.account_id, payload
            )
            if replay is not None:
                return replay
            fresh = self._enrollment(enrollment.id)
            if fresh.status not in (
                EnrollmentStatus.CONFIRMED,
                EnrollmentStatus.WAITLISTED,
            ):
                raise StateConflict("当前状态不允许撤回")
            was_confirmed = fresh.status is EnrollmentStatus.CONFIRMED
            self.enrollments.update_status(
                fresh.id, EnrollmentStatus.WITHDRAWN, reason.strip(), now
            )
            if was_confirmed:
                ticket = self.tickets.by_enrollment(fresh.id)
                if ticket is not None:
                    self.tickets.set_status(ticket.id, TicketStatus.VOID)
                self.jobs.create(
                    job_type=JobType.PROMOTE,
                    business_ref=fresh.tier_id,
                    event_id=fresh.event_id,
                    run_at=now,
                    now=now,
                )
            self.audit.write(
                actor_id=actor.account_id,
                action="ENROLL_WITHDRAW",
                target_type="enrollment",
                target_id=fresh.id,
                result=AuditResult.SUCCESS,
                reason=reason.strip(),
                state_change=(
                    "已确认 → 已撤回，释放名额并触发递补"
                    if was_confirmed
                    else "候补中 → 已撤回，退出队列"
                ),
                event_id=fresh.event_id,
                request_id=request_id,
            )
            result: dict[str, object] = {
                "kind": "WITHDRAWN",
                "enrollment_id": fresh.id,
                "enrollment_code": fresh.code,
                "released": was_confirmed,
                "tier_id": fresh.tier_id,
            }
            self.ledger.remember(
                request_id, "WITHDRAW", actor.account_id, payload, result, now
            )
        return result

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def list_mine(self, actor: Actor) -> list[dict[str, object]]:
        """我的报名，附带候补位置与票码可见性。"""
        rows = self.enrollments.list_by_account(actor.account_id)
        items = []
        for row in rows:
            status = EnrollmentStatus(str(row["status"]))
            enrollment = self.enrollments.by_id(int(row["id"]))
            assert enrollment is not None
            position = (
                self.enrollments.queue_position(enrollment)
                if status is EnrollmentStatus.WAITLISTED
                else None
            )
            ticket_visible = (
                status
                in (
                    EnrollmentStatus.CONFIRMED,
                    EnrollmentStatus.CHECKED_IN,
                )
                and row.get("opaque_code") is not None
            )
            if status is EnrollmentStatus.WAITLISTED:
                hint = f"候补排队中，前面还有 {max(0, (position or 1) - 1)} 人"
            elif status is EnrollmentStatus.CHECKED_IN:
                checked_at = row.get("checked_in_at")
                hint = (
                    f"已于 {format_display(parse_iso(checked_at))} 验票入场"
                    if checked_at
                    else "已验票入场"
                )
            elif status is EnrollmentStatus.WITHDRAWN:
                hint = "已撤回，票码已失效"
            elif status is EnrollmentStatus.CANCELED:
                hint = "活动已取消，票码已失效"
            elif status is EnrollmentStatus.ABSENT:
                hint = "场次已结束且未验票，记录为缺席"
            else:
                hint = "凭票码或二维码入场"
            row["queue_position"] = position
            row["ticket_visible"] = bool(ticket_visible)
            row["hint"] = hint
            items.append(row)
        return items

    def ticket_for(self, actor: Actor, enrollment_id: int) -> str | None:
        """取本人有效票码；其他状态或他人报名一律看不到。"""
        enrollment = self._enrollment(enrollment_id)
        if enrollment.account_id != actor.account_id:
            raise PermissionDenied("只能查看自己的电子票")
        if enrollment.status not in (
            EnrollmentStatus.CONFIRMED,
            EnrollmentStatus.CHECKED_IN,
        ):
            return None
        ticket = self.tickets.by_enrollment(enrollment.id)
        return None if ticket is None else ticket.opaque_code

    def session_enrollments(
        self, actor: Actor, session_id: int
    ) -> list[dict[str, object]]:
        """查看某场次名单，需要该活动的维护权限。"""
        session = self._session(session_id)
        event = self.events.by_id(session.event_id)
        if event is None:
            raise NotFound("活动不存在")
        if not (
            actor.is_platform_admin
            or event.organizer_id == actor.account_id
            or event.id in actor.organize_event_ids()
        ):
            raise PermissionDenied("没有该活动的名单查看权限")
        return self.enrollments.list_by_session(session.id)

    # ------------------------------------------------------------------
    # 后台任务使用的方法（调用方已经开启事务）
    # ------------------------------------------------------------------
    def promote_tier_locked(self, tier_id: int, now: datetime) -> int:
        """在事务内把同票种队首依次递补，直到没有余量或队列为空。"""
        promoted = 0
        for _ in range(MAX_PROMOTIONS_PER_JOB):
            tier = self.tiers.by_id(tier_id)
            if tier is None:
                break
            session = self._session(tier.session_id)
            event = self.events.by_id(session.event_id)
            if event is None or event.status is not EventStatus.PUBLISHED:
                break
            if now > session.deadline:
                break
            if self.tiers.occupancy(tier.id) >= tier.quota:
                break
            head = self.enrollments.waitlist_head(tier.id)
            if head is None:
                break
            self.enrollments.update_status(
                head.id, EnrollmentStatus.CONFIRMED, None, now
            )
            self.ticketing.issue_ticket_locked(head.id, now)
            self.jobs.create(
                job_type=JobType.DELIVER_NOTICE,
                business_ref=head.id,
                event_id=head.event_id,
                run_at=now,
                now=now,
                payload={
                    "kind": NoticeKind.PROMOTED.value,
                    "session_id": session.id,
                },
            )
            self.audit.write(
                actor_id=None,
                action="ENROLL_PROMOTE",
                target_type="enrollment",
                target_id=head.id,
                result=AuditResult.SUCCESS,
                state_change="候补中 → 已确认，占用释放名额并出票",
                event_id=head.event_id,
            )
            promoted += 1
        return promoted

    def expire_waitlist_locked(self, session_id: int, now: datetime) -> int:
        """截止后把仍在中候补的报名统一转成已撤回。"""
        session = self._session(session_id)
        if now < session.deadline:
            return 0
        expired = 0
        for item in self.enrollments.list_by_session(session.id):
            if EnrollmentStatus(str(item["status"])) is not EnrollmentStatus.WAITLISTED:
                continue
            self.enrollments.update_status(
                int(item["id"]),
                EnrollmentStatus.WITHDRAWN,
                "候补截止到期",
                now,
            )
            expired += 1
        if expired:
            self.audit.write(
                actor_id=None,
                action="WAITLIST_EXPIRE",
                target_type="session",
                target_id=session.id,
                result=AuditResult.SUCCESS,
                state_change=f"{expired} 条候补到期转已撤回",
                event_id=session.event_id,
            )
        return expired

    def mark_absent_locked(self, session_id: int, now: datetime) -> int:
        """场次结束后把仍为已确认的报名标记缺席。"""
        session = self._session(session_id)
        if now < session.ends_at:
            return 0
        absent = 0
        for item in self.enrollments.list_by_session(session.id):
            if EnrollmentStatus(str(item["status"])) is not EnrollmentStatus.CONFIRMED:
                continue
            self.enrollments.update_status(
                int(item["id"]), EnrollmentStatus.ABSENT, "场次结束未验票", now
            )
            absent += 1
        if absent:
            self.audit.write(
                actor_id=None,
                action="MARK_ABSENT",
                target_type="session",
                target_id=session.id,
                result=AuditResult.SUCCESS,
                state_change=f"{absent} 条已确认报名转缺席",
                event_id=session.event_id,
            )
        return absent

    # ------------------------------------------------------------------
    # 内部辅助
    # ------------------------------------------------------------------
    def _ensure_open(
        self, status: EventStatus, session: EventSession, now: datetime
    ) -> None:
        if status is not EventStatus.PUBLISHED:
            raise StateConflict("活动未发布或已取消")
        if now < session.open_at:
            raise DeadlinePassed("报名尚未开始")
        if now > session.deadline:
            raise DeadlinePassed("报名已截止")

    def _session(self, session_id: int) -> EventSession:
        session = self.sessions.by_id(session_id)
        if session is None:
            raise NotFound("场次不存在")
        return session

    def _tier(self, tier_id: int) -> Tier:
        tier = self.tiers.by_id(tier_id)
        if tier is None:
            raise NotFound("票种不存在")
        return tier

    def _enrollment(self, enrollment_id: int) -> Enrollment:
        enrollment = self.enrollments.by_id(enrollment_id)
        if enrollment is None:
            raise NotFound("报名记录不存在")
        return enrollment
