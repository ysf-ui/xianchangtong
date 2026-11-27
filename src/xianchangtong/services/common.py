"""服务层共用的小工具：口令摘要、载荷摘要与请求幂等。"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import datetime

from xianchangtong.domain.errors import IdempotencyConflict
from xianchangtong.domain.models import RequestRecord
from xianchangtong.infra.database import Database
from xianchangtong.infra.repositories import RequestRepository

PBKDF2_ITERATIONS = 200_000
SALT_BYTES = 16


def new_salt() -> str:
    """生成随机盐。"""
    return secrets.token_hex(SALT_BYTES)


def hash_password(password: str, salt: str) -> str:
    """用 PBKDF2-HMAC-SHA256 计算口令摘要。"""
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt),
        PBKDF2_ITERATIONS,
    )
    return digest.hex()


def verify_password(password: str, salt: str, expected: str) -> bool:
    """常量时间比较口令摘要。"""
    actual = hash_password(password, salt)
    return hmac.compare_digest(actual, expected)


def payload_digest(payload: dict[str, object]) -> str:
    """计算请求载荷摘要，键顺序无关。"""
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        default=str,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class RequestLedger:
    """请求记录的读写与校验。

    同标识、同操作、同操作者、同载荷的重放返回第一次的结果；任何一项不同
    都当作冲突拒绝，避免“换一个参数复用旧请求标识”绕过业务校验。
    """

    def __init__(self, db: Database) -> None:
        self.db = db
        self.repo = RequestRepository(db)

    def replay(
        self,
        request_id: str,
        operation: str,
        actor_id: int,
        payload: dict[str, object],
    ) -> dict[str, object] | None:
        """命中已有请求时返回原结果，否则返回 None。"""
        record = self.repo.by_request_id(request_id)
        if record is None:
            return None
        digest = payload_digest(payload)
        if (
            record.operation != operation
            or record.actor_id != actor_id
            or record.payload_digest != digest
        ):
            raise IdempotencyConflict("同一请求标识不能用于不同的操作或参数")
        return json.loads(record.result_json)

    def remember(
        self,
        request_id: str,
        operation: str,
        actor_id: int,
        payload: dict[str, object],
        result: dict[str, object],
        now: datetime,
    ) -> None:
        """在业务事务内保存结果。"""
        self.repo.create(
            request_id=request_id,
            operation=operation,
            actor_id=actor_id,
            payload_digest=payload_digest(payload),
            result_json=json.dumps(result, ensure_ascii=False, sort_keys=True),
            now=now,
        )

    def find(self, request_id: str) -> RequestRecord | None:
        """只读查询，供界面解释重放行为。"""
        return self.repo.by_request_id(request_id)
