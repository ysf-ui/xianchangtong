"""活动维护、审核发布与查询服务。

这里是活动中最“重”的一块：状态流转、场次票种编辑限制、发布时冻结时间
地点配额、以及面向参与者的检索，都集中在 :class:`EventService` 里。
"""

from __future__ import annotations

from datetime import datetime

from xianchangtong.domain.clock import Clock, format_display, to_iso
from xianchangtong.domain.enums import (
    AuditResult,
    EnrollmentStatus,
    EventStatus,
    JobType,
    NoticeKind,
    ReviewStatus,
    Role,
    TicketStatus,
)
from xianchangtong.domain.errors import (
    NotFound,
    PermissionDenied,
    StateConflict,
    ValidationError,
)
from xianchangtong.domain.models import (
    Actor,
    Event,
    EventSession,
    Revision,
    Tier,
)
from xianchangtong.infra.database import Database
from xianchangtong.infra.repositories import (
    EnrollmentRepository,
    EventRepository,
    EventSessionRepository,
    GrantRepository,
    JobRepository,
    NoticeRepository,
    RevisionRepository,
    TicketRepository,
    TierRepository,
)
from xianchangtong.services.audit import AuditService
from xianchangtong.services.permissions import (
    ensure_event_manager,
    ensure_event_owner,
    ensure_reviewer,
)

CHECKIN_LEAD_MINUTES = 30


def _session_state(session: EventSession, remaining: int, now: datetime) -> str:
    """计算场次对参与者的报名可用性。"""
    if now < session.open_at:
        return "未开始"
    if now > session.deadline:
        return "已截止"
    if remaining <= 0:
        return "已满额"
    return "可报名"


class EventService:
    """活动的增删改查、审核、发布与取消。"""

    def __init__(self, db: Database, clock: Clock, audit: AuditService) -> None:
        self.db = db
        self.clock = clock
        self.audit = audit
        self.events = EventRepository(db)
        self.revisions = RevisionRepository(db)
        self.sessions = EventSessionRepository(db)
        self.tiers = TierRepository(db)
        self.grants = GrantRepository(db)
        self.jobs = JobRepository(db)
        self.notices = NoticeRepository(db)
        self.enrollments = EnrollmentRepository(db)
        self.tickets = TicketRepository(db)

    # ------------------------------------------------------------------
    # 草稿维护
    # ------------------------------------------------------------------
    def create_draft(
        self,
        actor: Actor,
        title: str,
        description: str,
        category: str,
        city: str,
    ) -> Event:
        """新建活动草稿，并给创建者一份该活动的组织者授权。"""
        clean_title = title.strip()
        if not clean_title:
            raise ValidationError("活动标题不能为空")
        if not category.strip() or not city.strip():
            raise ValidationError("分类和城市不能为空")
        now = self.clock.now()
        with self.db.transaction():
            event = self.events.create(
                organizer_id=actor.account_id,
                category=category.strip(),
                city=city.strip(),
                now=now,
            )
            self.revisions.create(
                event_id=event.id,
                version=1,
                title=clean_title,
                description=description.strip(),
                review_status=ReviewStatus.DRAFT,
                now=now,
            )
            self.grants.create(
                account_id=actor.account_id,
                role=Role.ORGANIZER,
                event_id=event.id,
                session_id=None,
                granted_by=actor.account_id,
                now=now,
            )
            self.audit.write(
                actor_id=actor.account_id,
                action="EVENT_CREATE",
                target_type="event",
                target_id=event.id,
                result=AuditResult.SUCCESS,
                state_change=f"{event.code} 新建草稿",
                event_id=event.id,
            )
            return self.events.by_id(event.id) or event

    def update_content(
        self,
        actor: Actor,
        event_id: int,
        title: str,
        description: str,
        category: str,
        city: str,
    ) -> Revision:
        """修改标题、简介、分类与城市。

        待审核版本锁定编辑；已发布活动只能提交简介修订；被驳回或已通过的
        版本再次编辑时，会创建一个新版本并回到草稿。
        """
        event = self._get_event(event_id)
        ensure_event_manager(actor, event)
        if event.status is EventStatus.PENDING_REVIEW:
            raise StateConflict("待审核版本已锁定，不能修改")
        if event.status is EventStatus.PUBLISHED:
            raise StateConflict("已发布活动只能提交简介修订")
        if not title.strip():
            raise ValidationError("活动标题不能为空")
        now = self.clock.now()
        with self.db.transaction():
            revision = self._working_revision(event, now)
            self.revisions.update_content(
                revision.id, title.strip(), description.strip()
            )
            self.events.update(
                event.id,
                category=category.strip() or event.category,
                city=city.strip() or event.city,
            )
            self.audit.write(
                actor_id=actor.account_id,
                action="EVENT_EDIT",
                target_type="event",
                target_id=event.id,
                result=AuditResult.SUCCESS,
                state_change=f"编辑版本 v{revision.version}",
                event_id=event.id,
            )
        return self.revisions.by_id(revision.id)  # type: ignore[return-value]

    def _working_revision(self, event: Event, now: datetime) -> Revision:
        """取得当前可编辑的版本，必要时新建。"""
        latest = self.revisions.latest(event.id)
        if latest is None:
            latest = self.revisions.create(
                event_id=event.id,
                version=event.current_version,
                title="",
                description="",
                review_status=ReviewStatus.DRAFT,
                now=now,
            )
        if latest.review_status is ReviewStatus.DRAFT:
            return latest
        version = latest.version + 1
        revision = self.revisions.create(
            event_id=event.id,
            version=version,
            title=latest.title,
            description=latest.description,
            review_status=ReviewStatus.DRAFT,
            now=now,
        )
        self.events.update(
            event.id,
            status=EventStatus.DRAFT.value,
            current_version=version,
        )
        return revision

    def add_session(
        self,
        actor: Actor,
        event_id: int,
        venue: str,
        capacity: int,
        open_at: datetime,
        deadline: datetime,
        starts_at: datetime,
        ends_at: datetime,
    ) -> EventSession:
        """追加场次。只在草稿状态下允许。"""
        event = self._get_event(event_id)
        ensure_event_manager(actor, event)
        self._ensure_draft(event)
        self._validate_window(open_at, deadline, starts_at, ends_at)
        if capacity <= 0:
            raise ValidationError("场次容量必须大于 0")
        if not venue.strip():
            raise ValidationError("场地不能为空")
        now = self.clock.now()
        with self.db.transaction():
            session = self.sessions.create(
                event_id=event.id,
                sequence_no=self.sessions.next_sequence(event.id),
                venue=venue.strip(),
                capacity=capacity,
                open_at=open_at,
                deadline=deadline,
                starts_at=starts_at,
                ends_at=ends_at,
                now=now,
            )
            self.audit.write(
                actor_id=actor.account_id,
                action="SESSION_CREATE",
                target_type="session",
                target_id=session.id,
                result=AuditResult.SUCCESS,
                state_change=f"场次 {session.sequence_no} 新建",
                event_id=event.id,
            )
            return session

    def update_session(
        self,
        actor: Actor,
        event_id: int,
        session_id: int,
        venue: str,
        capacity: int,
        open_at: datetime,
        deadline: datetime,
        starts_at: datetime,
        ends_at: datetime,
    ) -> None:
        """修改场次。"""
        event = self._get_event(event_id)
        ensure_event_manager(actor, event)
        self._ensure_draft(event)
        self._validate_window(open_at, deadline, starts_at, ends_at)
        session = self._get_session(session_id)
        if session.event_id != event.id:
            raise ValidationError("场次不属于该活动")
        self._ensure_quota_fits(event.id, session.id, capacity)
        with self.db.transaction():
            self.sessions.update(
                session.id,
                venue=venue.strip(),
                capacity=capacity,
                open_at=open_at,
                deadline=deadline,
                starts_at=starts_at,
                ends_at=ends_at,
            )
            self.audit.write(
                actor_id=actor.account_id,
                action="SESSION_EDIT",
                target_type="session",
                target_id=session.id,
                result=AuditResult.SUCCESS,
                state_change="修改场次时间与容量",
                event_id=event.id,
            )

    def delete_session(self, actor: Actor, event_id: int, session_id: int) -> None:
        """删除场次及其票种。"""
        event = self._get_event(event_id)
        ensure_event_manager(actor, event)
        self._ensure_draft(event)
        session = self._get_session(session_id)
        if session.event_id != event.id:
            raise ValidationError("场次不属于该活动")
        with self.db.transaction():
            for tier in self.tiers.list_by_session(session.id):
                self.tiers.delete(tier.id)
            self.sessions.delete(session.id)
            self.audit.write(
                actor_id=actor.account_id,
                action="SESSION_DELETE",
                target_type="session",
                target_id=session.id,
                result=AuditResult.SUCCESS,
                state_change="删除场次",
                event_id=event.id,
            )

    def add_tier(
        self,
        actor: Actor,
        event_id: int,
        session_id: int,
        name: str,
        quota: int,
    ) -> Tier:
        """追加票种，并即时校验配额之和不超过场次容量。"""
        event = self._get_event(event_id)
        ensure_event_manager(actor, event)
        self._ensure_draft(event)
        session = self._get_session(session_id)
        if session.event_id != event.id:
            raise ValidationError("票种必须属于该活动的场次")
        if quota <= 0:
            raise ValidationError("票种配额必须大于 0")
        if not name.strip():
            raise ValidationError("票种名称不能为空")
        used = sum(tier.quota for tier in self.tiers.list_by_session(session.id))
        if used + quota > session.capacity:
            raise ValidationError(
                f"票种配额之和 {used + quota} 超过场次容量 {session.capacity}"
            )
        if any(
            tier.name == name.strip() for tier in self.tiers.list_by_session(session.id)
        ):
            raise ValidationError("同场次票种名称不能重复")
        now = self.clock.now()
        with self.db.transaction():
            tier = self.tiers.create(
                session_id=session.id,
                name=name.strip(),
                quota=quota,
                now=now,
            )
            self.audit.write(
                actor_id=actor.account_id,
                action="TIER_CREATE",
                target_type="tier",
                target_id=tier.id,
                result=AuditResult.SUCCESS,
                state_change=f"新增票种 {tier.name} 配额 {quota}",
                event_id=event.id,
            )
            return tier

    def delete_tier(self, actor: Actor, event_id: int, tier_id: int) -> None:
        """删除票种。"""
        event = self._get_event(event_id)
        ensure_event_manager(actor, event)
        self._ensure_draft(event)
        tier = self.tiers.by_id(tier_id)
        if tier is None:
            raise NotFound("票种不存在")
        session = self._get_session(tier.session_id)
        if session.event_id != event.id:
            raise ValidationError("票种不属于该活动")
        with self.db.transaction():
            self.tiers.delete(tier.id)
            self.audit.write(
                actor_id=actor.account_id,
                action="TIER_DELETE",
                target_type="tier",
                target_id=tier.id,
                result=AuditResult.SUCCESS,
                state_change="删除票种",
                event_id=event.id,
            )

    # ------------------------------------------------------------------
    # 审核与发布
    # ------------------------------------------------------------------
    def submit_review(self, actor: Actor, event_id: int) -> Revision:
        """提交当前版本审核，提交前统一校验场次、票种与配额。"""
        event = self._get_event(event_id)
        ensure_event_manager(actor, event)
        if event.status is not EventStatus.DRAFT:
            raise StateConflict("只有草稿可以提交审核")
        revision = self.revisions.latest(event.id)
        if revision is None or revision.review_status is not ReviewStatus.DRAFT:
            raise StateConflict("当前版本不可提交")
        sessions = self.sessions.list_by_event(event.id)
        if not sessions:
            raise ValidationError("提交审核前至少需要一个场次")
        for session in sessions:
            tiers = self.tiers.list_by_session(session.id)
            if not tiers:
                raise ValidationError(f"场次 {session.sequence_no} 至少需要一个票种")
            allocated = sum(tier.quota for tier in tiers)
            if allocated > session.capacity:
                raise ValidationError(
                    f"场次 {session.sequence_no} 票种配额之和 {allocated} "
                    f"超过容量 {session.capacity}"
                )
        now = self.clock.now()
        with self.db.transaction():
            self.revisions.mark_submitted(revision.id, now)
            self.revisions.set_review(
                revision.id, ReviewStatus.PENDING, None, None, now
            )
            self.events.update(event.id, status=EventStatus.PENDING_REVIEW.value)
            self.audit.write(
                actor_id=actor.account_id,
                action="EVENT_SUBMIT_REVIEW",
                target_type="event",
                target_id=event.id,
                result=AuditResult.SUCCESS,
                state_change=f"v{revision.version} 提交审核",
                event_id=event.id,
            )
        return self.revisions.by_id(revision.id)  # type: ignore[return-value]

    def review_revision(
        self,
        actor: Actor,
        revision_id: int,
        approve: bool,
        reason: str = "",
    ) -> Revision:
        """审核待审版本。驳回必须填写原因，且不能审核自己的活动。"""
        revision = self.revisions.by_id(revision_id)
        if revision is None:
            raise NotFound("版本不存在")
        event = self._get_event(revision.event_id)
        ensure_reviewer(actor, event.organizer_id)
        if revision.review_status is not ReviewStatus.PENDING:
            raise StateConflict("该版本不在待审核状态")
        if not approve and not reason.strip():
            raise ValidationError("驳回必须填写原因")
        now = self.clock.now()
        with self.db.transaction():
            if approve:
                self.revisions.set_review(
                    revision.id, ReviewStatus.APPROVED, None, actor.account_id, now
                )
                if event.status is EventStatus.PENDING_REVIEW:
                    self.events.update(event.id, status=EventStatus.APPROVED.value)
                    state = f"v{revision.version} 审核通过"
                else:
                    self.events.update(event.id, public_revision_id=revision.id)
                    state = f"v{revision.version} 简介修订通过并替换公开版本"
                result = AuditResult.SUCCESS
            else:
                self.revisions.set_review(
                    revision.id,
                    ReviewStatus.REJECTED,
                    reason.strip(),
                    actor.account_id,
                    now,
                )
                if event.status is EventStatus.PENDING_REVIEW:
                    self.events.update(event.id, status=EventStatus.DRAFT.value)
                state = f"v{revision.version} 被驳回：{reason.strip()}"
                result = AuditResult.SUCCESS
            self.audit.write(
                actor_id=actor.account_id,
                action="EVENT_REVIEW",
                target_type="event",
                target_id=event.id,
                result=result,
                reason=reason.strip() or None,
                state_change=state,
                event_id=event.id,
            )
        return self.revisions.by_id(revision.id)  # type: ignore[return-value]

    def publish(self, actor: Actor, event_id: int) -> Event:
        """发布审核通过的活动，并安排到期清理与缺席标记任务。"""
        event = self._get_event(event_id)
        ensure_event_owner(actor, event)
        if event.status is not EventStatus.APPROVED:
            raise StateConflict("只有审核通过的活动可以发布")
        revision = self.revisions.latest(event.id)
        if revision is None or revision.review_status is not ReviewStatus.APPROVED:
            raise StateConflict("没有已通过的版本")
        now = self.clock.now()
        with self.db.transaction():
            self.events.update(
                event.id,
                status=EventStatus.PUBLISHED.value,
                public_revision_id=revision.id,
                published_at=to_iso(now),
            )
            for session in self.sessions.list_by_event(event.id):
                self.jobs.create(
                    job_type=JobType.EXPIRE_WAITLIST,
                    business_ref=session.id,
                    event_id=event.id,
                    run_at=session.deadline,
                    now=now,
                )
                self.jobs.create(
                    job_type=JobType.MARK_ABSENT,
                    business_ref=session.id,
                    event_id=event.id,
                    run_at=session.ends_at,
                    now=now,
                )
            self.audit.write(
                actor_id=actor.account_id,
                action="EVENT_PUBLISH",
                target_type="event",
                target_id=event.id,
                result=AuditResult.SUCCESS,
                state_change="活动发布，时间地点与配额锁定",
                event_id=event.id,
            )
        published = self.events.by_id(event.id)
        assert published is not None
        return published

    def propose_revision(
        self,
        actor: Actor,
        event_id: int,
        title: str,
        description: str,
    ) -> Revision:
        """已发布活动提交简介修订，通过前继续展示原公开版本。"""
        event = self._get_event(event_id)
        ensure_event_manager(actor, event)
        if event.status is not EventStatus.PUBLISHED:
            raise StateConflict("只有已发布活动可以提交简介修订")
        if not title.strip():
            raise ValidationError("活动标题不能为空")
        latest = self.revisions.latest(event.id)
        assert latest is not None
        now = self.clock.now()
        with self.db.transaction():
            revision = self.revisions.create(
                event_id=event.id,
                version=latest.version + 1,
                title=title.strip(),
                description=description.strip(),
                review_status=ReviewStatus.PENDING,
                now=now,
            )
            self.revisions.mark_submitted(revision.id, now)
            self.events.update(event.id, current_version=revision.version)
            self.audit.write(
                actor_id=actor.account_id,
                action="EVENT_REVISION_SUBMIT",
                target_type="event",
                target_id=event.id,
                result=AuditResult.SUCCESS,
                state_change=f"提交简介修订 v{revision.version}，原简介继续公开",
                event_id=event.id,
            )
        return self.revisions.by_id(revision.id)  # type: ignore[return-value]

    def cancel_event(self, actor: Actor, event_id: int, reason: str) -> int:
        """整场取消。要求所有场次都还没开场，原因必填。"""
        event = self._get_event(event_id)
        ensure_event_manager(actor, event)
        if not reason.strip():
            raise ValidationError("取消原因必填")
        if event.status is EventStatus.CANCELED:
            raise StateConflict("活动已取消")
        if event.status is not EventStatus.PUBLISHED:
            raise StateConflict("只有已发布的活动可以取消")
        now = self.clock.now()
        sessions = self.sessions.list_by_event(event.id)
        if not sessions:
            raise StateConflict("活动没有场次")
        if any(session.starts_at <= now for session in sessions):
            raise StateConflict("已有场次开场，不能整场取消")
        affected = 0
        with self.db.transaction():
            for session in sessions:
                for item in self.enrollments.list_by_session(session.id):
                    status = EnrollmentStatus(str(item["status"]))
                    if status not in (
                        EnrollmentStatus.WAITLISTED,
                        EnrollmentStatus.CONFIRMED,
                        EnrollmentStatus.CHECKED_IN,
                    ):
                        continue
                    enrollment = self.enrollments.by_id(int(item["id"]))
                    assert enrollment is not None
                    self.enrollments.update_status(
                        enrollment.id,
                        EnrollmentStatus.CANCELED,
                        reason.strip(),
                        now,
                    )
                    ticket = self.tickets.by_enrollment(enrollment.id)
                    if ticket is not None:
                        self.tickets.set_status(ticket.id, TicketStatus.VOID)
                    affected += 1
            self.jobs.cancel_for_event(event.id, now)
            self.events.update(
                event.id,
                status=EventStatus.CANCELED.value,
                canceled_at=to_iso(now),
                cancel_reason=reason.strip(),
            )
            for session in sessions:
                for item in self.enrollments.list_by_session(session.id):
                    if (
                        EnrollmentStatus(str(item["status"]))
                        is not EnrollmentStatus.CANCELED
                    ):
                        continue
                    self._schedule_cancel_notice(
                        int(item["id"]), event.id, session.id, now
                    )
            self.audit.write(
                actor_id=actor.account_id,
                action="EVENT_CANCEL",
                target_type="event",
                target_id=event.id,
                result=AuditResult.SUCCESS,
                reason=reason.strip(),
                state_change=f"整场取消，{affected} 条报名转已取消",
                event_id=event.id,
            )
        return affected

    def _schedule_cancel_notice(
        self, enrollment_id: int, event_id: int, session_id: int, now: datetime
    ) -> None:
        """为取消通知安排一个投递任务。"""
        self.jobs.create(
            job_type=JobType.DELIVER_NOTICE,
            business_ref=enrollment_id,
            event_id=event_id,
            run_at=now,
            now=now,
            payload={"kind": NoticeKind.CANCELED.value, "session_id": session_id},
        )

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def search(
        self,
        actor: Actor | None,
        keyword: str = "",
        category: str = "",
        city: str = "",
        date_from: str = "",
        date_to: str = "",
        available_only: bool = False,
        page: int = 1,
        page_size: int = 6,
    ) -> dict[str, object]:
        """按关键词、分类、城市、日期与余量检索已发布活动。"""
        if date_from and date_to and date_from > date_to:
            raise ValidationError("日期区间的起止顺序颠倒了")
        safe_page = max(1, page)
        limit = max(1, page_size)
        ids = self.events.search_ids(
            keyword.strip(),
            category.strip(),
            city.strip(),
            date_from,
            date_to,
            available_only,
            limit,
            (safe_page - 1) * limit,
        )
        total = self.events.count_search(
            keyword.strip(),
            category.strip(),
            city.strip(),
            date_from,
            date_to,
            available_only,
        )
        cards = [self.card(event_id) for event_id in ids]
        return {
            "items": [card for card in cards if card is not None],
            "total": total,
            "page": safe_page,
            "page_size": limit,
        }

    def card(self, event_id: int) -> dict[str, object] | None:
        """活动卡片视图，取最早的可报名场次。"""
        event = self.events.by_id(event_id)
        if event is None or event.status is not EventStatus.PUBLISHED:
            return None
        revision = (
            self.revisions.by_id(event.public_revision_id)
            if event.public_revision_id
            else None
        )
        sessions = self.sessions.list_by_event(event.id)
        tiers = {session.id: self.tiers.view(session.id) for session in sessions}
        now = self.clock.now()
        best = None
        best_remaining = 0
        for session in sessions:
            remaining = sum(
                max(0, int(tier["quota"]) - int(tier["used"]))
                for tier in tiers[session.id]
            )
            if best is None or session.starts_at < best.starts_at:
                best = session
                best_remaining = remaining
        assert best is not None
        all_remaining = sum(
            max(0, int(tier["quota"]) - int(tier["used"])) for tier in tiers[best.id]
        )
        return {
            "id": event.id,
            "code": event.code,
            "title": revision.title if revision else "（无标题）",
            "category": event.category,
            "city": event.city,
            "starts_at": best.starts_at,
            "starts_text": format_display(best.starts_at),
            "venue": best.venue,
            "remaining": all_remaining,
            "state": _session_state(best, all_remaining, now),
            "best_remaining": best_remaining,
        }

    def detail(self, event_id: int) -> dict[str, object]:
        """活动详情：当前公开版本、场次、票种与余量。"""
        event = self.events.by_id(event_id)
        if event is None:
            raise NotFound("活动不存在")
        public_revision = (
            self.revisions.by_id(event.public_revision_id)
            if event.public_revision_id
            else None
        )
        latest = self.revisions.latest(event.id)
        now = self.clock.now()
        session_views = []
        for session in self.sessions.list_by_event(event.id):
            tier_views = self.tiers.view(session.id)
            remaining = sum(
                max(0, int(tier["quota"]) - int(tier["used"])) for tier in tier_views
            )
            session_views.append(
                {
                    "id": session.id,
                    "sequence_no": session.sequence_no,
                    "venue": session.venue,
                    "capacity": session.capacity,
                    "open_at": session.open_at,
                    "deadline": session.deadline,
                    "starts_at": session.starts_at,
                    "ends_at": session.ends_at,
                    "window_text": (
                        f"{format_display(session.open_at)} 至 "
                        f"{format_display(session.deadline)}"
                    ),
                    "time_text": (
                        f"{format_display(session.starts_at)} - "
                        f"{format_display(session.ends_at)[-5:]}"
                    ),
                    "remaining": remaining,
                    "state": _session_state(session, remaining, now),
                    "tiers": tier_views,
                }
            )
        return {
            "event": event,
            "public_revision": public_revision,
            "latest_revision": latest,
            "sessions": session_views,
            "status_label": event.status.label,
        }

    def list_owned(self, actor: Actor) -> list[dict[str, object]]:
        """组织者工作台的活动列表。"""
        if actor.is_platform_admin:
            events = self.events.list_all()
        else:
            events = self.events.list_by_organizer(actor.account_id)
            for extra_id in sorted(actor.organize_event_ids()):
                event = self.events.by_id(extra_id)
                if event is not None and event not in events:
                    events.append(event)
        items = []
        for event in events:
            latest = self.revisions.latest(event.id)
            items.append(
                {
                    "id": event.id,
                    "code": event.code,
                    "title": latest.title if latest else "（无标题）",
                    "status": event.status.value,
                    "status_label": event.status.label,
                    "category": event.category,
                    "city": event.city,
                    "version": event.current_version,
                    "published": event.status is EventStatus.PUBLISHED,
                }
            )
        return items

    def pending_reviews(self, actor: Actor) -> list[dict[str, object]]:
        """审核队列。标注不可自审的条目。"""
        if not actor.is_platform_admin:
            raise PermissionDenied("需要平台管理员权限")
        return self.revisions.pending_for_reviewer(actor.account_id)

    def revision_view(self, revision_id: int) -> Revision:
        """按主键取版本。"""
        revision = self.revisions.by_id(revision_id)
        if revision is None:
            raise NotFound("版本不存在")
        return revision

    # ------------------------------------------------------------------
    # 内部辅助
    # ------------------------------------------------------------------
    def _get_event(self, event_id: int) -> Event:
        event = self.events.by_id(event_id)
        if event is None:
            raise NotFound("活动不存在")
        return event

    def _get_session(self, session_id: int) -> EventSession:
        session = self.sessions.by_id(session_id)
        if session is None:
            raise NotFound("场次不存在")
        return session

    @staticmethod
    def _ensure_draft(event: Event) -> None:
        if event.status is not EventStatus.DRAFT:
            raise StateConflict("只有草稿状态可以编辑场次和票种")

    def _validate_window(
        self,
        open_at: datetime,
        deadline: datetime,
        starts_at: datetime,
        ends_at: datetime,
    ) -> None:
        if not open_at < deadline:
            raise ValidationError("报名开始时间必须早于截止时间")
        if deadline > starts_at:
            raise ValidationError("报名截止时间不能晚于开场时间")
        if not starts_at < ends_at:
            raise ValidationError("开场时间必须早于结束时间")

    def _ensure_quota_fits(self, event_id: int, session_id: int, capacity: int) -> None:
        """修改场次容量时确认现有票种配额装得下。"""
        allocated = sum(tier.quota for tier in self.tiers.list_by_session(session_id))
        if allocated > capacity:
            raise ValidationError(
                f"现有票种配额之和 {allocated} 超过新的场次容量 {capacity}"
            )
