"""持久任务调度。

任务和执行结果一起提交，失败时 5 秒后重试，重试前重新校验业务前提，而不
是沿用上一次的判断。递补任务只处理“此刻还能不能递补”，所以即使任务积压
或者被重复投递，也不会把已取消的活动重新激活。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from xianchangtong.domain.clock import Clock, to_iso
from xianchangtong.domain.enums import AuditResult, JobStatus, JobType, NoticeKind
from xianchangtong.domain.models import Actor, Job
from xianchangtong.infra.database import Database
from xianchangtong.infra.repositories import (
    EnrollmentRepository,
    EventRepository,
    EventSessionRepository,
    JobRepository,
    NoticeRepository,
)
from xianchangtong.services.audit import AuditService
from xianchangtong.services.booking import BookingService

RETRY_DELAY = timedelta(seconds=5)


class SchedulerService:
    """按到期时间执行待处理任务。"""

    def __init__(
        self,
        db: Database,
        clock: Clock,
        audit: AuditService,
        booking: BookingService,
    ) -> None:
        self.db = db
        self.clock = clock
        self.audit = audit
        self.booking = booking
        self.jobs = JobRepository(db)
        self.notices = NoticeRepository(db)
        self.enrollments = EnrollmentRepository(db)
        self.events = EventRepository(db)
        self.sessions = EventSessionRepository(db)

    def run_due(self, now: datetime | None = None, limit: int = 200) -> dict[str, int]:
        """执行所有到期任务，返回处理、重试数量。"""
        moment = now or self.clock.now()
        processed = 0
        retried = 0
        for job in self.jobs.due(moment, limit):
            try:
                with self.db.transaction():
                    fresh = self.jobs.by_id(job.id)
                    if fresh is None or fresh.status is not JobStatus.PENDING:
                        continue
                    self._dispatch(fresh, moment)
                    self.jobs.complete(fresh.id, moment)
                processed += 1
            except Exception as exc:  # noqa: BLE001 - 任务失败需要兜底重试
                retried += 1
                with self.db.transaction():
                    self.jobs.fail(
                        job.id,
                        f"{type(exc).__name__}: {exc}",
                        moment + RETRY_DELAY,
                        moment,
                    )
        return {"processed": processed, "retried": retried}

    def run_until_idle(
        self, now: datetime | None = None, max_rounds: int = 20
    ) -> dict[str, int]:
        """反复执行直到没有到期任务，供演示与测试使用。"""
        moment = now or self.clock.now()
        total_processed = 0
        total_retried = 0
        for _ in range(max_rounds):
            result = self.run_due(moment)
            total_processed += result["processed"]
            total_retried += result["retried"]
            if result["processed"] == 0:
                break
            moment = self.clock.now() if now is None else now
        return {"processed": total_processed, "retried": total_retried}

    def pending_count(self) -> int:
        """待处理任务数，工作台用来提示后台是否还有活。"""
        return self.jobs.pending_count()

    def _dispatch(self, job: Job, now: datetime) -> None:
        """按任务类型执行，调用方已在事务内。"""
        if job.type is JobType.DELIVER_NOTICE:
            self._deliver_notice(job, now)
        elif job.type is JobType.PROMOTE:
            self.booking.promote_tier_locked(job.business_ref, now)
        elif job.type is JobType.EXPIRE_WAITLIST:
            self.booking.expire_waitlist_locked(job.business_ref, now)
        elif job.type is JobType.MARK_ABSENT:
            self.booking.mark_absent_locked(job.business_ref, now)
        else:
            raise ValueError(f"未知任务类型: {job.type}")

    def _deliver_notice(self, job: Job, now: datetime) -> None:
        """投递站内通知。同一报名同一类型只留一条。"""
        enrollment = self.enrollments.by_id(job.business_ref)
        if enrollment is None:
            raise ValueError("通知对应的报名不存在")
        payload = json.loads(job.payload) if job.payload else {}
        kind_value = str(payload.get("kind", NoticeKind.CONFIRMED.value))
        kind = NoticeKind(kind_value)
        session_id = int(payload.get("session_id", enrollment.session_id))
        dedup_key = f"{enrollment.id}:{kind.value}"
        self.notices.create(
            kind=kind,
            recipient_id=enrollment.account_id,
            event_id=enrollment.event_id,
            session_id=session_id,
            enrollment_id=enrollment.id,
            occurred_at=now,
            dedup_key=dedup_key,
        )
        self.audit.write(
            actor_id=None,
            action="NOTICE_DELIVER",
            target_type="enrollment",
            target_id=enrollment.id,
            result=AuditResult.SUCCESS,
            state_change=f"投递 {kind.label}",
            event_id=enrollment.event_id,
        )

    def cancel_for_event(
        self, actor: Actor, event_id: int, now: datetime | None = None
    ) -> int:
        """活动取消时停止该活动下所有待执行任务。"""
        moment = now or self.clock.now()
        with self.db.transaction():
            return self.jobs.cancel_for_event(event_id, moment)

    def next_run_text(self) -> str:
        """下一个待执行任务的计划时间，供调试输出。"""
        rows = self.db.query(
            "SELECT next_run_at FROM jobs WHERE status = 'PENDING' "
            "ORDER BY next_run_at LIMIT 1"
        )
        return to_iso(self.clock.now()) if not rows else str(rows[0]["next_run_at"])
