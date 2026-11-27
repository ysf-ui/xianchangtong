"""仓储层。

每个仓储只负责一种聚合的读写和行到模型的转换；跨对象的业务判断不放在
这里。所有仓储共用 :class:`~xianchangtong.infra.database.Database` 的连接，
因此服务层把仓储调用包进事务时，它们会自动落在同一个事务里。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime

from xianchangtong.domain.clock import parse_iso, to_iso
from xianchangtong.domain.enums import (
    AuditResult,
    EnrollmentStatus,
    EventStatus,
    JobStatus,
    JobType,
    NoticeKind,
    ReviewStatus,
    Role,
    TicketStatus,
)
from xianchangtong.domain.models import (
    Account,
    CheckIn,
    Enrollment,
    Event,
    EventSession,
    Grant,
    Job,
    LoginSession,
    RequestRecord,
    Revision,
    Ticket,
    Tier,
)
from xianchangtong.infra.database import Database

# 占用票种配额的状态，SQL 里会重复出现，集中在这里维护。
OCCUPYING_STATUSES = ("CONFIRMED", "CHECKED_IN", "ABSENT")
ACTIVE_STATUSES = ("WAITLISTED", "CONFIRMED", "CHECKED_IN")


def _dt(value: str | None) -> datetime | None:
    """把可空时间字符串转成时间对象。"""
    return None if value is None else parse_iso(value)


def _code(db: Database, name: str, prefix: str, width: int = 4) -> str:
    """原子地取下一个业务编号。"""
    row = db.query_one(
        """
        INSERT INTO counters(name, value) VALUES (?, 1)
        ON CONFLICT(name) DO UPDATE SET value = value + 1
        RETURNING value
        """,
        (name,),
    )
    assert row is not None
    return f"{prefix}-{row['value']:0{width}d}"


class AccountRepository:
    """账号仓储。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    def create(
        self,
        nickname: str,
        password_hash: str,
        password_salt: str,
        now: datetime,
    ) -> Account:
        """写入新账号并返回模型。"""
        code = _code(self.db, "account", "U")
        self.db.execute(
            """
            INSERT INTO accounts(code, nickname, password_hash, password_salt,
                                 is_active, created_at)
            VALUES (?, ?, ?, ?, 1, ?)
            """,
            (code, nickname, password_hash, password_salt, to_iso(now)),
        )
        account = self.by_nickname(nickname)
        assert account is not None
        return account

    def by_id(self, account_id: int) -> Account | None:
        """按主键查找。"""
        row = self.db.query_one("SELECT * FROM accounts WHERE id = ?", (account_id,))
        return None if row is None else self._to_model(row)

    def by_nickname(self, nickname: str) -> Account | None:
        """按昵称查找，昵称不区分大小写。"""
        row = self.db.query_one(
            "SELECT * FROM accounts WHERE nickname = ? COLLATE NOCASE",
            (nickname,),
        )
        return None if row is None else self._to_model(row)

    def list_all(self) -> list[Account]:
        """按创建顺序列出全部账号。"""
        rows = self.db.query("SELECT * FROM accounts ORDER BY id")
        return [self._to_model(row) for row in rows]

    @staticmethod
    def _to_model(row: sqlite3.Row) -> Account:
        return Account(
            id=row["id"],
            code=row["code"],
            nickname=row["nickname"],
            password_hash=row["password_hash"],
            password_salt=row["password_salt"],
            is_active=bool(row["is_active"]),
            created_at=parse_iso(row["created_at"]),
        )


class SessionRepository:
    """登录会话仓储。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    def create(
        self,
        account_id: int,
        token: str,
        created_at: datetime,
        expires_at: datetime,
    ) -> LoginSession:
        """写入会话。"""
        self.db.execute(
            """
            INSERT INTO login_sessions(token, account_id, created_at, expires_at)
            VALUES (?, ?, ?, ?)
            """,
            (token, account_id, to_iso(created_at), to_iso(expires_at)),
        )
        session = self.by_token(token)
        assert session is not None
        return session

    def by_token(self, token: str) -> LoginSession | None:
        """按令牌查找会话。"""
        row = self.db.query_one(
            "SELECT * FROM login_sessions WHERE token = ?", (token,)
        )
        if row is None:
            return None
        return LoginSession(
            id=row["id"],
            token=row["token"],
            account_id=row["account_id"],
            created_at=parse_iso(row["created_at"]),
            expires_at=parse_iso(row["expires_at"]),
            revoked_at=_dt(row["revoked_at"]),
        )

    def revoke(self, session_id: int, now: datetime) -> None:
        """撤销单个会话。"""
        self.db.execute(
            "UPDATE login_sessions SET revoked_at = ? "
            "WHERE id = ? AND revoked_at IS NULL",
            (to_iso(now), session_id),
        )

    def revoke_all(self, account_id: int, now: datetime) -> None:
        """撤销某个账号的全部有效会话，用于管理员封禁等场景。"""
        self.db.execute(
            """
            UPDATE login_sessions SET revoked_at = ?
            WHERE account_id = ? AND revoked_at IS NULL
            """,
            (to_iso(now), account_id),
        )


class GrantRepository:
    """角色授权仓储。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    def create(
        self,
        account_id: int,
        role: Role,
        event_id: int | None,
        session_id: int | None,
        granted_by: int,
        now: datetime,
    ) -> Grant:
        """写入授权。"""
        self.db.execute(
            """
            INSERT INTO grants(account_id, role, event_id, session_id,
                               granted_by, granted_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (account_id, role.value, event_id, session_id, granted_by, to_iso(now)),
        )
        grant_id = int(self.db.scalar("SELECT last_insert_rowid()"))
        grant = self.by_id(grant_id)
        assert grant is not None
        return grant

    def by_id(self, grant_id: int) -> Grant | None:
        """按主键查找。"""
        row = self.db.query_one("SELECT * FROM grants WHERE id = ?", (grant_id,))
        return None if row is None else self._to_model(row)

    def active_for_account(self, account_id: int) -> list[Grant]:
        """返回账号当前有效的授权。"""
        rows = self.db.query(
            """
            SELECT * FROM grants
            WHERE account_id = ? AND revoked_at IS NULL
            ORDER BY id
            """,
            (account_id,),
        )
        return [self._to_model(row) for row in rows]

    def revoke(self, grant_id: int, now: datetime) -> None:
        """撤销授权。"""
        self.db.execute(
            "UPDATE grants SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
            (to_iso(now), grant_id),
        )

    def list_view(
        self,
        account_id: int | None = None,
        include_revoked: bool = False,
    ) -> list[dict[str, object]]:
        """联表列出授权，供工作台展示。"""
        clauses = []
        params: list[object] = []
        if account_id is not None:
            clauses.append("g.account_id = ?")
            params.append(account_id)
        if not include_revoked:
            clauses.append("g.revoked_at IS NULL")
        where = " AND ".join(clauses) if clauses else "1 = 1"
        rows = self.db.query(
            f"""
            SELECT g.*, a.nickname, a.code AS account_code,
                   e.code AS event_code, e.id AS event_id,
                   s.venue, s.starts_at
            FROM grants g
            JOIN accounts a ON a.id = g.account_id
            LEFT JOIN events e ON e.id = g.event_id
            LEFT JOIN event_sessions s ON s.id = g.session_id
            WHERE {where}
            ORDER BY g.id DESC
            """,
            params,
        )
        return [dict(row) for row in rows]

    @staticmethod
    def _to_model(row: sqlite3.Row) -> Grant:
        return Grant(
            id=row["id"],
            account_id=row["account_id"],
            role=Role(row["role"]),
            event_id=row["event_id"],
            session_id=row["session_id"],
            granted_by=row["granted_by"],
            granted_at=parse_iso(row["granted_at"]),
            revoked_at=_dt(row["revoked_at"]),
        )


class EventRepository:
    """活动仓储。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    def create(
        self,
        organizer_id: int,
        category: str,
        city: str,
        now: datetime,
    ) -> Event:
        """新建草稿活动。"""
        code = _code(self.db, "event", "EVT", width=3)
        self.db.execute(
            """
            INSERT INTO events(code, organizer_id, category, city, status,
                               current_version, created_at)
            VALUES (?, ?, ?, ?, ?, 1, ?)
            """,
            (code, organizer_id, category, city, EventStatus.DRAFT.value, to_iso(now)),
        )
        event = self.by_code(code)
        assert event is not None
        return event

    def by_id(self, event_id: int) -> Event | None:
        """按主键查找。"""
        row = self.db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
        return None if row is None else self._to_model(row)

    def by_code(self, code: str) -> Event | None:
        """按业务编号查找。"""
        row = self.db.query_one("SELECT * FROM events WHERE code = ?", (code,))
        return None if row is None else self._to_model(row)

    def list_by_organizer(self, organizer_id: int) -> list[Event]:
        """列出某人负责的活动，新活动在前。"""
        rows = self.db.query(
            "SELECT * FROM events WHERE organizer_id = ? ORDER BY id DESC",
            (organizer_id,),
        )
        return [self._to_model(row) for row in rows]

    def list_all(self) -> list[Event]:
        """按编号列出全部活动。"""
        rows = self.db.query("SELECT * FROM events ORDER BY id DESC")
        return [self._to_model(row) for row in rows]

    def update(self, event_id: int, **fields: object) -> None:
        """按字段更新活动，只允许白名单列。"""
        allowed = {
            "category",
            "city",
            "status",
            "current_version",
            "public_revision_id",
            "published_at",
            "canceled_at",
            "cancel_reason",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"不允许更新的字段: {sorted(unknown)}")
        if not fields:
            return
        assignments = ", ".join(f"{name} = ?" for name in fields)
        params = list(fields.values()) + [event_id]
        self.db.execute(f"UPDATE events SET {assignments} WHERE id = ?", params)

    def organize_ids_for_account(self, account_id: int) -> list[int]:
        """查询某账号作为组织者的活动主键。"""
        rows = self.db.query(
            "SELECT id FROM events WHERE organizer_id = ?", (account_id,)
        )
        return [int(row["id"]) for row in rows]

    def search_ids(
        self,
        keyword: str,
        category: str,
        city: str,
        date_from: str,
        date_to: str,
        available_only: bool,
        limit: int,
        offset: int,
    ) -> list[int]:
        """按筛选条件返回稳定排序的活动主键。

        日期与可用性必须命中同一个场次，所以条件都挂在 ``event_sessions``
        上；同一活动在多个场次命中时只返回一次，排序取最早命中的开场时间。
        """
        where, params = self._search_clause(
            keyword, category, city, date_from, date_to, available_only
        )
        rows = self.db.query(
            f"""
            SELECT e.id, MIN(s.starts_at) AS first_start
            FROM events e
            JOIN event_sessions s ON s.event_id = e.id
            JOIN revisions r ON r.id = e.public_revision_id
            WHERE {where}
            GROUP BY e.id
            ORDER BY first_start ASC, e.code ASC
            LIMIT ? OFFSET ?
            """,
            [*params, limit, offset],
        )
        return [int(row["id"]) for row in rows]

    def count_search(
        self,
        keyword: str,
        category: str,
        city: str,
        date_from: str,
        date_to: str,
        available_only: bool,
    ) -> int:
        """返回筛选结果条数。"""
        where, params = self._search_clause(
            keyword, category, city, date_from, date_to, available_only
        )
        value = self.db.scalar(
            f"""
            SELECT COUNT(DISTINCT e.id)
            FROM events e
            JOIN event_sessions s ON s.event_id = e.id
            JOIN revisions r ON r.id = e.public_revision_id
            WHERE {where}
            """,
            params,
        )
        return int(value or 0)

    @staticmethod
    def _search_clause(
        keyword: str,
        category: str,
        city: str,
        date_from: str,
        date_to: str,
        available_only: bool,
    ) -> tuple[str, list[object]]:
        clauses = ["e.status = 'PUBLISHED'"]
        params: list[object] = []
        if keyword:
            like = f"%{keyword}%"
            clauses.append(
                "(r.title LIKE ? OR r.description LIKE ? OR s.venue LIKE ?"
                " OR e.category LIKE ? OR e.city LIKE ?)"
            )
            params.extend([like, like, like, like, like])
        if category:
            clauses.append("e.category = ?")
            params.append(category)
        if city:
            clauses.append("e.city = ?")
            params.append(city)
        if date_from:
            clauses.append("date(s.starts_at) >= date(?)")
            params.append(date_from)
        if date_to:
            clauses.append("date(s.starts_at) <= date(?)")
            params.append(date_to)
        if available_only:
            placeholders = ", ".join("?" for _ in OCCUPYING_STATUSES)
            clauses.append(
                f"""
                EXISTS (
                    SELECT 1 FROM tiers t
                    WHERE t.session_id = s.id
                      AND t.quota > (
                          SELECT COUNT(*) FROM enrollments en
                          WHERE en.tier_id = t.id
                            AND en.status IN ({placeholders})
                      )
                )
                """
            )
            params.extend(OCCUPYING_STATUSES)
        return " AND ".join(clauses), params

    @staticmethod
    def _to_model(row: sqlite3.Row) -> Event:
        return Event(
            id=row["id"],
            code=row["code"],
            organizer_id=row["organizer_id"],
            category=row["category"],
            city=row["city"],
            status=EventStatus(row["status"]),
            current_version=row["current_version"],
            public_revision_id=row["public_revision_id"],
            created_at=parse_iso(row["created_at"]),
            published_at=_dt(row["published_at"]),
            canceled_at=_dt(row["canceled_at"]),
            cancel_reason=row["cancel_reason"],
        )


class RevisionRepository:
    """活动版本仓储。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    def create(
        self,
        event_id: int,
        version: int,
        title: str,
        description: str,
        review_status: ReviewStatus,
        now: datetime,
    ) -> Revision:
        """写入新版本。"""
        self.db.execute(
            """
            INSERT INTO revisions(event_id, version, title, description,
                                  review_status, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (event_id, version, title, description, review_status.value, to_iso(now)),
        )
        revision_id = int(self.db.scalar("SELECT last_insert_rowid()"))
        revision = self.by_id(revision_id)
        assert revision is not None
        return revision

    def by_id(self, revision_id: int) -> Revision | None:
        """按主键查找。"""
        row = self.db.query_one("SELECT * FROM revisions WHERE id = ?", (revision_id,))
        return None if row is None else self._to_model(row)

    def by_version(self, event_id: int, version: int) -> Revision | None:
        """按活动与版本号查找。"""
        row = self.db.query_one(
            "SELECT * FROM revisions WHERE event_id = ? AND version = ?",
            (event_id, version),
        )
        return None if row is None else self._to_model(row)

    def latest(self, event_id: int) -> Revision | None:
        """返回活动的最大版本。"""
        row = self.db.query_one(
            "SELECT * FROM revisions WHERE event_id = ? ORDER BY version DESC LIMIT 1",
            (event_id,),
        )
        return None if row is None else self._to_model(row)

    def update_content(self, revision_id: int, title: str, description: str) -> None:
        """修改草稿或待审版本的标题与简介。"""
        self.db.execute(
            "UPDATE revisions SET title = ?, description = ? WHERE id = ?",
            (title, description, revision_id),
        )

    def set_review(
        self,
        revision_id: int,
        status: ReviewStatus,
        reason: str | None,
        reviewer_id: int | None,
        now: datetime,
    ) -> None:
        """写入审核结论。"""
        self.db.execute(
            """
            UPDATE revisions
            SET review_status = ?, review_reason = ?, reviewed_by = ?, reviewed_at = ?
            WHERE id = ?
            """,
            (status.value, reason, reviewer_id, to_iso(now), revision_id),
        )

    def mark_submitted(self, revision_id: int, now: datetime) -> None:
        """记录提交审核时间。"""
        self.db.execute(
            "UPDATE revisions SET submitted_at = ? WHERE id = ?",
            (to_iso(now), revision_id),
        )

    def list_by_event(self, event_id: int) -> list[Revision]:
        """列出活动的全部版本，旧版本在前。"""
        rows = self.db.query(
            "SELECT * FROM revisions WHERE event_id = ? ORDER BY version",
            (event_id,),
        )
        return [self._to_model(row) for row in rows]

    def pending_for_reviewer(self, reviewer_id: int) -> list[dict[str, object]]:
        """列出待审版本，并标注审核人是否同时是活动组织者。"""
        rows = self.db.query(
            """
            SELECT r.*, e.code AS event_code, e.organizer_id, e.status AS event_status,
                   e.public_revision_id, a.nickname AS organizer_name
            FROM revisions r
            JOIN events e ON e.id = r.event_id
            JOIN accounts a ON a.id = e.organizer_id
            WHERE r.review_status = 'PENDING'
            ORDER BY r.submitted_at ASC, r.id ASC
            """
        )
        result: list[dict[str, object]] = []
        for row in rows:
            item = dict(row)
            item["can_review"] = row["organizer_id"] != reviewer_id
            result.append(item)
        return result

    @staticmethod
    def _to_model(row: sqlite3.Row) -> Revision:
        return Revision(
            id=row["id"],
            event_id=row["event_id"],
            version=row["version"],
            title=row["title"],
            description=row["description"],
            review_status=ReviewStatus(row["review_status"]),
            review_reason=row["review_reason"],
            submitted_at=_dt(row["submitted_at"]),
            reviewed_by=row["reviewed_by"],
            reviewed_at=_dt(row["reviewed_at"]),
            created_at=parse_iso(row["created_at"]),
        )


class EventSessionRepository:
    """场次仓储。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    def create(
        self,
        event_id: int,
        sequence_no: int,
        venue: str,
        capacity: int,
        open_at: datetime,
        deadline: datetime,
        starts_at: datetime,
        ends_at: datetime,
        now: datetime,
    ) -> EventSession:
        """写入场次。"""
        self.db.execute(
            """
            INSERT INTO event_sessions(event_id, sequence_no, venue, capacity,
                                       open_at, deadline, starts_at, ends_at,
                                       created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                sequence_no,
                venue,
                capacity,
                to_iso(open_at),
                to_iso(deadline),
                to_iso(starts_at),
                to_iso(ends_at),
                to_iso(now),
            ),
        )
        session = self.by_id(int(self.db.scalar("SELECT last_insert_rowid()")))
        assert session is not None
        return session

    def by_id(self, session_id: int) -> EventSession | None:
        """按主键查找。"""
        row = self.db.query_one(
            "SELECT * FROM event_sessions WHERE id = ?", (session_id,)
        )
        return None if row is None else self._to_model(row)

    def list_by_event(self, event_id: int) -> list[EventSession]:
        """按场次序号列出。"""
        rows = self.db.query(
            "SELECT * FROM event_sessions WHERE event_id = ? ORDER BY sequence_no",
            (event_id,),
        )
        return [self._to_model(row) for row in rows]

    def update(
        self,
        session_id: int,
        venue: str,
        capacity: int,
        open_at: datetime,
        deadline: datetime,
        starts_at: datetime,
        ends_at: datetime,
    ) -> None:
        """修改场次，只在草稿状态下允许。"""
        self.db.execute(
            """
            UPDATE event_sessions
            SET venue = ?, capacity = ?, open_at = ?, deadline = ?,
                starts_at = ?, ends_at = ?
            WHERE id = ?
            """,
            (
                venue,
                capacity,
                to_iso(open_at),
                to_iso(deadline),
                to_iso(starts_at),
                to_iso(ends_at),
                session_id,
            ),
        )

    def delete(self, session_id: int) -> None:
        """删除场次，连带票种由服务层先清理。"""
        self.db.execute("DELETE FROM event_sessions WHERE id = ?", (session_id,))

    def next_sequence(self, event_id: int) -> int:
        """取下一个场次序号。"""
        value = self.db.scalar(
            "SELECT COALESCE(MAX(sequence_no), 0) + 1 "
            "FROM event_sessions WHERE event_id = ?",
            (event_id,),
        )
        return int(value or 1)

    def list_view(self, organizer_id: int | None = None) -> list[dict[str, object]]:
        """联表列出场次，含活动标题与容量统计。"""
        params: list[object] = []
        clause = ""
        if organizer_id is not None:
            clause = "WHERE e.organizer_id = ?"
            params.append(organizer_id)
        rows = self.db.query(
            f"""
            SELECT s.*, e.code AS event_code, e.status AS event_status,
                   e.public_revision_id,
                   (SELECT COALESCE(SUM(t.quota), 0) FROM tiers t
                    WHERE t.session_id = s.id) AS allocated,
                   (SELECT COUNT(*) FROM enrollments en
                    WHERE en.session_id = s.id
                      AND en.status IN (
                          'CONFIRMED', 'CHECKED_IN', 'ABSENT'
                      )) AS occupied,
                   (SELECT COUNT(*) FROM enrollments en
                    WHERE en.session_id = s.id
                      AND en.status = 'WAITLISTED') AS waiting
            FROM event_sessions s
            JOIN events e ON e.id = s.event_id
            {clause}
            ORDER BY s.starts_at, s.id
            """,
            params,
        )
        return [dict(row) for row in rows]

    @staticmethod
    def _to_model(row: sqlite3.Row) -> EventSession:
        return EventSession(
            id=row["id"],
            event_id=row["event_id"],
            sequence_no=row["sequence_no"],
            venue=row["venue"],
            capacity=row["capacity"],
            open_at=parse_iso(row["open_at"]),
            deadline=parse_iso(row["deadline"]),
            starts_at=parse_iso(row["starts_at"]),
            ends_at=parse_iso(row["ends_at"]),
        )


class TierRepository:
    """票种仓储。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    def create(self, session_id: int, name: str, quota: int, now: datetime) -> Tier:
        """写入票种。"""
        self.db.execute(
            """
            INSERT INTO tiers(session_id, name, quota, next_queue_number, created_at)
            VALUES (?, ?, ?, 1, ?)
            """,
            (session_id, name, quota, to_iso(now)),
        )
        tier = self.by_id(int(self.db.scalar("SELECT last_insert_rowid()")))
        assert tier is not None
        return tier

    def by_id(self, tier_id: int) -> Tier | None:
        """按主键查找。"""
        row = self.db.query_one("SELECT * FROM tiers WHERE id = ?", (tier_id,))
        return None if row is None else self._to_model(row)

    def list_by_session(self, session_id: int) -> list[Tier]:
        """按创建顺序列出票种。"""
        rows = self.db.query(
            "SELECT * FROM tiers WHERE session_id = ? ORDER BY id", (session_id,)
        )
        return [self._to_model(row) for row in rows]

    def delete(self, tier_id: int) -> None:
        """删除票种，只在草稿编辑时使用。"""
        self.db.execute("DELETE FROM tiers WHERE id = ?", (tier_id,))

    def allocate_queue_number(self, tier_id: int) -> int:
        """在锁内分配下一个候补队号。"""
        row = self.db.query_one(
            """
            UPDATE tiers SET next_queue_number = next_queue_number + 1
            WHERE id = ?
            RETURNING next_queue_number - 1 AS queue_number
            """,
            (tier_id,),
        )
        assert row is not None
        return int(row["queue_number"])

    def occupancy(self, tier_id: int) -> int:
        """已占用配额数。"""
        placeholders = ", ".join("?" for _ in OCCUPYING_STATUSES)
        value = self.db.scalar(
            f"""
            SELECT COUNT(*) FROM enrollments
            WHERE tier_id = ? AND status IN ({placeholders})
            """,
            [tier_id, *OCCUPYING_STATUSES],
        )
        return int(value or 0)

    def waitlist_size(self, tier_id: int) -> int:
        """候补人数。"""
        value = self.db.scalar(
            "SELECT COUNT(*) FROM enrollments "
            "WHERE tier_id = ? AND status = 'WAITLISTED'",
            (tier_id,),
        )
        return int(value or 0)

    def view(self, session_id: int) -> list[dict[str, object]]:
        """联表列出票种余量。"""
        placeholders = ", ".join("?" for _ in OCCUPYING_STATUSES)
        rows = self.db.query(
            f"""
            SELECT t.*,
                   (SELECT COUNT(*) FROM enrollments en
                    WHERE en.tier_id = t.id
                      AND en.status IN ({placeholders})) AS used,
                   (SELECT COUNT(*) FROM enrollments en
                    WHERE en.tier_id = t.id
                      AND en.status = 'WAITLISTED') AS waiting
            FROM tiers t
            WHERE t.session_id = ?
            ORDER BY t.id
            """,
            [*OCCUPYING_STATUSES, session_id],
        )
        return [dict(row) for row in rows]

    @staticmethod
    def _to_model(row: sqlite3.Row) -> Tier:
        return Tier(
            id=row["id"],
            session_id=row["session_id"],
            name=row["name"],
            quota=row["quota"],
            next_queue_number=row["next_queue_number"],
            created_at=parse_iso(row["created_at"]),
        )


class EnrollmentRepository:
    """报名仓储。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    def create(
        self,
        account_id: int,
        event_id: int,
        session_id: int,
        tier_id: int,
        status: EnrollmentStatus,
        queue_number: int | None,
        title_snapshot: str,
        tier_snapshot: str,
        now: datetime,
    ) -> Enrollment:
        """写入报名记录。"""
        code = _code(self.db, "enrollment", "ENR", width=5)
        self.db.execute(
            """
            INSERT INTO enrollments(code, account_id, event_id, session_id, tier_id,
                                    status, queue_number, title_snapshot,
                                    tier_snapshot, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                code,
                account_id,
                event_id,
                session_id,
                tier_id,
                status.value,
                queue_number,
                title_snapshot,
                tier_snapshot,
                to_iso(now),
                to_iso(now),
            ),
        )
        enrollment_id = int(self.db.scalar("SELECT last_insert_rowid()"))
        enrollment = self.by_id(enrollment_id)
        assert enrollment is not None
        return enrollment

    def by_id(self, enrollment_id: int) -> Enrollment | None:
        """按主键查找。"""
        row = self.db.query_one(
            "SELECT * FROM enrollments WHERE id = ?", (enrollment_id,)
        )
        return None if row is None else self._to_model(row)

    def by_code(self, code: str) -> Enrollment | None:
        """按业务编号查找。"""
        row = self.db.query_one("SELECT * FROM enrollments WHERE code = ?", (code,))
        return None if row is None else self._to_model(row)

    def active_for(self, account_id: int, session_id: int) -> Enrollment | None:
        """查同一用户在同一场次的有效报名。"""
        placeholders = ", ".join("?" for _ in ACTIVE_STATUSES)
        row = self.db.query_one(
            f"""
            SELECT * FROM enrollments
            WHERE account_id = ? AND session_id = ?
              AND status IN ({placeholders})
            """,
            [account_id, session_id, *ACTIVE_STATUSES],
        )
        return None if row is None else self._to_model(row)

    def update_status(
        self,
        enrollment_id: int,
        status: EnrollmentStatus,
        reason: str | None,
        now: datetime,
    ) -> None:
        """变更报名状态，同时记录撤回原因。"""
        self.db.execute(
            """
            UPDATE enrollments
            SET status = ?, withdrawal_reason = COALESCE(?, withdrawal_reason),
                updated_at = ?
            WHERE id = ?
            """,
            (status.value, reason, to_iso(now), enrollment_id),
        )

    def waitlist_head(self, tier_id: int) -> Enrollment | None:
        """取同票种队号最小的候补。"""
        row = self.db.query_one(
            """
            SELECT * FROM enrollments
            WHERE tier_id = ? AND status = 'WAITLISTED'
            ORDER BY queue_number ASC, id ASC
            LIMIT 1
            """,
            (tier_id,),
        )
        return None if row is None else self._to_model(row)

    def queue_position(self, enrollment: Enrollment) -> int | None:
        """候补在当前队列中的位置，从 1 开始。"""
        if enrollment.queue_number is None:
            return None
        value = self.db.scalar(
            """
            SELECT COUNT(*) FROM enrollments
            WHERE tier_id = ? AND status = 'WAITLISTED' AND queue_number <= ?
            """,
            (enrollment.tier_id, enrollment.queue_number),
        )
        return int(value or 0)

    def list_by_account(self, account_id: int) -> list[dict[str, object]]:
        """列出某人的报名，并带上活动、场次和票务信息。"""
        rows = self.db.query(
            """
            SELECT en.*, e.code AS event_code, e.status AS event_status,
                   e.city, s.venue, s.starts_at, s.ends_at, s.deadline,
                   t.name AS tier_name, t.quota,
                   tk.opaque_code, tk.status AS ticket_status,
                   ci.checked_in_at
            FROM enrollments en
            JOIN events e ON e.id = en.event_id
            JOIN event_sessions s ON s.id = en.session_id
            JOIN tiers t ON t.id = en.tier_id
            LEFT JOIN tickets tk ON tk.enrollment_id = en.id
                 AND tk.status IN ('ACTIVE', 'USED')
            LEFT JOIN checkins ci ON ci.enrollment_id = en.id
            WHERE en.account_id = ?
            ORDER BY en.created_at DESC, en.id DESC
            """,
            (account_id,),
        )
        return [self._decorate(dict(row)) for row in rows]

    def list_by_session(self, session_id: int) -> list[dict[str, object]]:
        """列出一场的全部报名，供名单与统计使用。"""
        rows = self.db.query(
            """
            SELECT en.*, a.code AS account_code, a.nickname,
                   s.venue, s.starts_at, s.ends_at, s.deadline,
                   t.name AS tier_name,
                   ci.checked_in_at
            FROM enrollments en
            JOIN accounts a ON a.id = en.account_id
            JOIN event_sessions s ON s.id = en.session_id
            JOIN tiers t ON t.id = en.tier_id
            LEFT JOIN checkins ci ON ci.enrollment_id = en.id
            WHERE en.session_id = ?
            ORDER BY en.created_at, en.id
            """,
            (session_id,),
        )
        return [self._decorate(dict(row)) for row in rows]

    def status_counts(self, session_id: int) -> dict[str, int]:
        """按状态计数。"""
        rows = self.db.query(
            """
            SELECT status, COUNT(*) AS total FROM enrollments
            WHERE session_id = ?
            GROUP BY status
            """,
            (session_id,),
        )
        return {str(row["status"]): int(row["total"]) for row in rows}

    def count_checked_in(self, session_id: int) -> int:
        """已验票人数。"""
        value = self.db.scalar(
            "SELECT COUNT(*) FROM enrollments "
            "WHERE session_id = ? AND status = 'CHECKED_IN'",
            (session_id,),
        )
        return int(value or 0)

    def count_waitlisted(self, session_id: int) -> int:
        """候补人数。"""
        value = self.db.scalar(
            "SELECT COUNT(*) FROM enrollments "
            "WHERE session_id = ? AND status = 'WAITLISTED'",
            (session_id,),
        )
        return int(value or 0)

    @staticmethod
    def _decorate(item: dict[str, object]) -> dict[str, object]:
        """补上界面需要的中文状态与队列位置占位。"""
        item["status_label"] = EnrollmentStatus(str(item["status"])).label
        item["queue_position"] = None
        return item

    @staticmethod
    def _to_model(row: sqlite3.Row) -> Enrollment:
        return Enrollment(
            id=row["id"],
            code=row["code"],
            account_id=row["account_id"],
            event_id=row["event_id"],
            session_id=row["session_id"],
            tier_id=row["tier_id"],
            status=EnrollmentStatus(row["status"]),
            queue_number=row["queue_number"],
            withdrawal_reason=row["withdrawal_reason"],
            title_snapshot=row["title_snapshot"],
            tier_snapshot=row["tier_snapshot"],
            created_at=parse_iso(row["created_at"]),
            updated_at=parse_iso(row["updated_at"]),
        )


class TicketRepository:
    """电子票仓储。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    def create(self, enrollment_id: int, opaque_code: str, now: datetime) -> Ticket:
        """签发电子票。"""
        self.db.execute(
            """
            INSERT INTO tickets(enrollment_id, opaque_code, status, issued_at)
            VALUES (?, ?, 'ACTIVE', ?)
            """,
            (enrollment_id, opaque_code, to_iso(now)),
        )
        ticket = self.by_enrollment(enrollment_id)
        assert ticket is not None
        return ticket

    def by_enrollment(self, enrollment_id: int) -> Ticket | None:
        """取报名当前的票。"""
        row = self.db.query_one(
            """
            SELECT * FROM tickets
            WHERE enrollment_id = ? AND status IN ('ACTIVE', 'USED')
            """,
            (enrollment_id,),
        )
        return None if row is None else self._to_model(row)

    def by_code(self, opaque_code: str) -> Ticket | None:
        """按票码查找。"""
        row = self.db.query_one(
            "SELECT * FROM tickets WHERE opaque_code = ?", (opaque_code,)
        )
        return None if row is None else self._to_model(row)

    def set_status(self, ticket_id: int, status: TicketStatus) -> None:
        """修改票状态。"""
        self.db.execute(
            "UPDATE tickets SET status = ? WHERE id = ?", (status.value, ticket_id)
        )

    @staticmethod
    def _to_model(row: sqlite3.Row) -> Ticket:
        return Ticket(
            id=row["id"],
            enrollment_id=row["enrollment_id"],
            opaque_code=row["opaque_code"],
            status=TicketStatus(row["status"]),
            issued_at=parse_iso(row["issued_at"]),
        )


class CheckInRepository:
    """验票事实仓储。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    def create(self, enrollment_id: int, scanner_id: int, now: datetime) -> CheckIn:
        """记录首次验票。"""
        self.db.execute(
            """
            INSERT INTO checkins(enrollment_id, scanner_id, checked_in_at)
            VALUES (?, ?, ?)
            """,
            (enrollment_id, scanner_id, to_iso(now)),
        )
        checkin = self.by_enrollment(enrollment_id)
        assert checkin is not None
        return checkin

    def by_enrollment(self, enrollment_id: int) -> CheckIn | None:
        """查某报名的验票事实。"""
        row = self.db.query_one(
            "SELECT * FROM checkins WHERE enrollment_id = ?", (enrollment_id,)
        )
        if row is None:
            return None
        return CheckIn(
            id=row["id"],
            enrollment_id=row["enrollment_id"],
            scanner_id=row["scanner_id"],
            checked_in_at=parse_iso(row["checked_in_at"]),
        )

    def count_for_session(self, session_id: int) -> int:
        """统计某场次的验票人数。"""
        value = self.db.scalar(
            """
            SELECT COUNT(*) FROM checkins ci
            JOIN enrollments en ON en.id = ci.enrollment_id
            WHERE en.session_id = ?
            """,
            (session_id,),
        )
        return int(value or 0)


class NoticeRepository:
    """站内通知仓储。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    def create(
        self,
        kind: NoticeKind,
        recipient_id: int,
        event_id: int,
        session_id: int,
        enrollment_id: int,
        occurred_at: datetime,
        dedup_key: str,
    ) -> bool:
        """插入通知；``dedup_key`` 冲突时静默跳过并返回 False。"""
        cursor = self.db.execute(
            """
            INSERT OR IGNORE INTO notices(kind, recipient_id, event_id, session_id,
                                          enrollment_id, occurred_at, dedup_key)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                kind.value,
                recipient_id,
                event_id,
                session_id,
                enrollment_id,
                to_iso(occurred_at),
                dedup_key,
            ),
        )
        return cursor.rowcount > 0

    def list_for(self, recipient_id: int) -> list[dict[str, object]]:
        """列出某人的通知，新的在前。"""
        rows = self.db.query(
            """
            SELECT n.*, e.code AS event_code, en.title_snapshot,
                   en.status AS enrollment_status, s.venue, s.starts_at,
                   t.name AS tier_name
            FROM notices n
            JOIN events e ON e.id = n.event_id
            JOIN enrollments en ON en.id = n.enrollment_id
            JOIN event_sessions s ON s.id = n.session_id
            JOIN tiers t ON t.id = en.tier_id
            WHERE n.recipient_id = ?
            ORDER BY n.occurred_at DESC, n.id DESC
            """,
            (recipient_id,),
        )
        result = []
        for row in rows:
            item = dict(row)
            item["kind_label"] = NoticeKind(str(item["kind"])).label
            item["entry_enabled"] = EnrollmentStatus(
                str(item["enrollment_status"])
            ).is_active
            result.append(item)
        return result

    def mark_read(self, notice_id: int, recipient_id: int, now: datetime) -> None:
        """标记已读，只能操作自己的通知。"""
        self.db.execute(
            "UPDATE notices SET read_at = ? WHERE id = ? AND recipient_id = ?",
            (to_iso(now), notice_id, recipient_id),
        )

    def count_unread(self, recipient_id: int) -> int:
        """未读数量。"""
        value = self.db.scalar(
            "SELECT COUNT(*) FROM notices WHERE recipient_id = ? AND read_at IS NULL",
            (recipient_id,),
        )
        return int(value or 0)


class AuditRepository:
    """审计仓储，只提供写入与查询，没有更新和删除。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    def create(
        self,
        actor_id: int | None,
        action: str,
        target_type: str,
        target_id: int | None,
        event_id: int | None,
        request_id: str | None,
        result: AuditResult,
        reason: str | None,
        state_change: str | None,
        now: datetime,
    ) -> None:
        """写入一条审计。"""
        self.db.execute(
            """
            INSERT INTO audits(actor_id, action, target_type, target_id, event_id,
                               request_id, result, reason, state_change, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                actor_id,
                action,
                target_type,
                target_id,
                event_id,
                request_id,
                result.value,
                reason,
                state_change,
                to_iso(now),
            ),
        )

    def query(
        self,
        event_scope: list[int] | None,
        event_id: int | None,
        actor_id: int | None,
        action: str,
        result: str,
        date_from: str,
        date_to: str,
        request_id: str,
        limit: int,
        offset: int,
    ) -> list[dict[str, object]]:
        """按条件检索审计。``event_scope`` 为 None 表示不限范围。"""
        where, params = self._clause(
            event_scope,
            event_id,
            actor_id,
            action,
            result,
            date_from,
            date_to,
            request_id,
        )
        rows = self.db.query(
            f"""
            SELECT au.*, a.nickname AS actor_name, a.code AS actor_code,
                   e.code AS event_code
            FROM audits au
            LEFT JOIN accounts a ON a.id = au.actor_id
            LEFT JOIN events e ON e.id = au.event_id
            WHERE {where}
            ORDER BY au.created_at DESC, au.id DESC
            LIMIT ? OFFSET ?
            """,
            [*params, limit, offset],
        )
        result_rows = []
        for row in rows:
            item = dict(row)
            item["result_label"] = AuditResult(str(item["result"])).label
            result_rows.append(item)
        return result_rows

    def count(
        self,
        event_scope: list[int] | None,
        event_id: int | None,
        actor_id: int | None,
        action: str,
        result: str,
        date_from: str,
        date_to: str,
        request_id: str,
    ) -> int:
        """统计符合条件的审计条数。"""
        where, params = self._clause(
            event_scope,
            event_id,
            actor_id,
            action,
            result,
            date_from,
            date_to,
            request_id,
        )
        value = self.db.scalar(f"SELECT COUNT(*) FROM audits au WHERE {where}", params)
        return int(value or 0)

    @staticmethod
    def _clause(
        event_scope: list[int] | None,
        event_id: int | None,
        actor_id: int | None,
        action: str,
        result: str,
        date_from: str,
        date_to: str,
        request_id: str,
    ) -> tuple[str, list[object]]:
        clauses = ["1 = 1"]
        params: list[object] = []
        if event_scope is not None:
            if not event_scope:
                return "0 = 1", []
            placeholders = ", ".join("?" for _ in event_scope)
            clauses.append(f"au.event_id IN ({placeholders})")
            params.extend(event_scope)
        if event_id is not None:
            clauses.append("au.event_id = ?")
            params.append(event_id)
        if actor_id is not None:
            clauses.append("au.actor_id = ?")
            params.append(actor_id)
        if action:
            clauses.append("au.action = ?")
            params.append(action)
        if result:
            clauses.append("au.result = ?")
            params.append(result)
        if date_from:
            clauses.append("date(au.created_at) >= date(?)")
            params.append(date_from)
        if date_to:
            clauses.append("date(au.created_at) <= date(?)")
            params.append(date_to)
        if request_id:
            clauses.append("au.request_id = ?")
            params.append(request_id)
        return " AND ".join(clauses), params


class JobRepository:
    """持久任务仓储。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    def create(
        self,
        job_type: JobType,
        business_ref: int,
        event_id: int | None,
        run_at: datetime,
        now: datetime,
        payload: dict[str, object] | None = None,
    ) -> Job:
        """创建一个待执行任务。"""
        self.db.execute(
            """
            INSERT INTO jobs(type, business_ref, event_id, payload, status,
                             attempts, next_run_at, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'PENDING', 0, ?, ?, ?)
            """,
            (
                job_type.value,
                business_ref,
                event_id,
                None if payload is None else json.dumps(payload, ensure_ascii=False),
                to_iso(run_at),
                to_iso(now),
                to_iso(now),
            ),
        )
        job = self.by_id(int(self.db.scalar("SELECT last_insert_rowid()")))
        assert job is not None
        return job

    def by_id(self, job_id: int) -> Job | None:
        """按主键查找。"""
        row = self.db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
        return None if row is None else self._to_model(row)

    def due(self, now: datetime, limit: int = 50) -> list[Job]:
        """取出到期的待执行任务。"""
        rows = self.db.query(
            """
            SELECT * FROM jobs
            WHERE status = 'PENDING' AND next_run_at <= ?
            ORDER BY next_run_at, id
            LIMIT ?
            """,
            (to_iso(now), limit),
        )
        return [self._to_model(row) for row in rows]

    def complete(self, job_id: int, now: datetime) -> None:
        """标记完成。"""
        self.db.execute(
            """
            UPDATE jobs SET status = 'DONE', updated_at = ?, last_error = NULL
            WHERE id = ?
            """,
            (to_iso(now), job_id),
        )

    def fail(
        self, job_id: int, error: str, next_run_at: datetime, now: datetime
    ) -> None:
        """记录失败并安排重试。"""
        self.db.execute(
            """
            UPDATE jobs
            SET attempts = attempts + 1, last_error = ?, next_run_at = ?,
                updated_at = ?, status = CASE WHEN attempts + 1 >= 5 THEN 'FAILED'
                                              ELSE 'PENDING' END
            WHERE id = ?
            """,
            (error, to_iso(next_run_at), to_iso(now), job_id),
        )

    def cancel_for_event(self, event_id: int, now: datetime) -> int:
        """活动取消后停止该活动下所有待执行任务。"""
        cursor = self.db.execute(
            """
            UPDATE jobs SET status = 'DONE', updated_at = ?, last_error = '事件已取消'
            WHERE event_id = ? AND status = 'PENDING'
            """,
            (to_iso(now), event_id),
        )
        return cursor.rowcount

    def pending_count(self) -> int:
        """待执行任务数量。"""
        value = self.db.scalar("SELECT COUNT(*) FROM jobs WHERE status = 'PENDING'")
        return int(value or 0)

    @staticmethod
    def _to_model(row: sqlite3.Row) -> Job:
        return Job(
            id=row["id"],
            type=JobType(row["type"]),
            business_ref=row["business_ref"],
            status=JobStatus(row["status"]),
            attempts=row["attempts"],
            next_run_at=parse_iso(row["next_run_at"]),
            last_error=row["last_error"],
            created_at=parse_iso(row["created_at"]),
            updated_at=parse_iso(row["updated_at"]),
            payload=row["payload"],
        )


class RequestRepository:
    """请求记录仓储。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    def by_request_id(self, request_id: str) -> RequestRecord | None:
        """按请求标识查找。"""
        row = self.db.query_one(
            "SELECT * FROM requests WHERE request_id = ?", (request_id,)
        )
        if row is None:
            return None
        return RequestRecord(
            id=row["id"],
            request_id=row["request_id"],
            operation=row["operation"],
            actor_id=row["actor_id"],
            payload_digest=row["payload_digest"],
            result_json=row["result_json"],
            created_at=parse_iso(row["created_at"]),
        )

    def create(
        self,
        request_id: str,
        operation: str,
        actor_id: int,
        payload_digest: str,
        result_json: str,
        now: datetime,
    ) -> None:
        """保存成功请求的结果。"""
        self.db.execute(
            """
            INSERT INTO requests(request_id, operation, actor_id, payload_digest,
                                 result_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (request_id, operation, actor_id, payload_digest, result_json, to_iso(now)),
        )
