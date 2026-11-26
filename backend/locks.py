"""写入短锁，防并发双写。

signboard-03「同时段窗发布互斥」：旧实现是 check-then-upsert，
``ON CONFLICT DO UPDATE`` 还会覆盖 holder，两个并发事务可能同时认为自己持锁
（无锁双成）。这里改成：

1. 先清掉本 key 的过期锁；
2. 存在未过期且 holder 不同的行 → :class:`LockBusy`（409）；
3. 否则纯 INSERT，靠 ``write_locks.lock_key`` 的 UNIQUE 约束兜底，
   并发下只有一个 INSERT 成功，另一个拿 ``IntegrityError`` → :class:`LockBusy`。

owner 由调用方保证“每次临界区唯一”（如 ``用户名#uuid``），这样即便同一账号
的两个并发会话也不会被当成可重入持有者而双成。
"""
from __future__ import annotations

import sqlite3
import time
import uuid

from fastapi import APIRouter, Header, HTTPException

from auth import current_user, require_writer
from db import connect

router = APIRouter(prefix="/api/locks", tags=["locks"])


class LockBusy(HTTPException):
    """锁已被其它活跃 owner 持有；败方应零正式改、只记争用痕。"""

    def __init__(self, lock_key: str, winner: str | None):
        self.lock_key = lock_key
        self.winner = winner or "other"
        super().__init__(status_code=409, detail=f"资源锁定中：{owner_name(self.winner)}")


def new_owner(username: str) -> str:
    return f"{username}#{uuid.uuid4().hex[:12]}"


def owner_name(owner: str | None) -> str:
    if not owner:
        return "unknown"
    return str(owner).split("#", 1)[0]


def acquire(lock_key: str, holder: str, ttl_sec: int = 20) -> None:
    now = time.time()
    conn = connect()
    try:
        conn.execute(
            "DELETE FROM write_locks WHERE lock_key=? AND expires_at<=?",
            (lock_key, now),
        )
        conn.commit()
        # 单条原子 INSERT OR IGNORE：UNIQUE(lock_key) 兜底，并发下只有一个
        # rowcount=1；冲突方 rowcount=0，再分辨“同 owner 续租”还是“他人持锁”。
        cur = conn.execute(
            "INSERT OR IGNORE INTO write_locks(lock_key,holder,expires_at) VALUES(?,?,?)",
            (lock_key, holder, now + ttl_sec),
        )
        if cur.rowcount == 1:
            conn.commit()
            return
        row = conn.execute(
            "SELECT holder, expires_at FROM write_locks WHERE lock_key=?",
            (lock_key,),
        ).fetchone()
        if row is not None and row["holder"] == holder:
            conn.execute(
                "UPDATE write_locks SET expires_at=? WHERE lock_key=?",
                (now + ttl_sec, lock_key),
            )
            conn.commit()
            return
        conn.rollback()
        raise LockBusy(lock_key, row["holder"] if row else "other")
    except LockBusy:
        raise
    except sqlite3.IntegrityError:
        row = conn.execute(
            "SELECT holder FROM write_locks WHERE lock_key=?",
            (lock_key,),
        ).fetchone()
        raise LockBusy(lock_key, row["holder"] if row else "other")
    finally:
        conn.close()


def acquire_many(lock_keys: list[str], holder: str, ttl_sec: int = 20) -> list[str]:
    """按字典序依次加锁（固定顺序防死锁）；任一失败则释放已得锁并抛出。"""
    ordered = sorted(set(lock_keys))
    acquired: list[str] = []
    try:
        for key in ordered:
            acquire(key, holder, ttl_sec)
            acquired.append(key)
    except LockBusy:
        for key in reversed(acquired):
            release(key, holder)
        raise
    return ordered


def release(lock_key: str, holder: str) -> None:
    conn = connect()
    try:
        conn.execute(
            "DELETE FROM write_locks WHERE lock_key=? AND holder=?",
            (lock_key, holder),
        )
        conn.commit()
    finally:
        conn.close()


@router.post("/acquire")
def api_acquire(body: dict, authorization: str | None = Header(default=None)):
    user = current_user(authorization)
    require_writer(user)
    key = (body.get("lock_key") or "").strip()
    if not key:
        raise HTTPException(400, "缺少 lock_key")
    acquire(key, user["username"], int(body.get("ttl_sec") or 20))
    return {"ok": True, "lock_key": key, "holder": user["username"]}


@router.post("/release")
def api_release(body: dict, authorization: str | None = Header(default=None)):
    user = current_user(authorization)
    require_writer(user)
    key = (body.get("lock_key") or "").strip()
    release(key, user["username"])
    return {"ok": True}
