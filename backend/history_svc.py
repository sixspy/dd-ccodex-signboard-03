"""变更历史与争用痕。

发布、撤屏、覆盖、时段窗变更全部同源落 ``change_history``。signboard-03 起，
并发抢锁的“争用”与“取舍（败方拒写）”分两段留痕，落败会话只留痕、零正式改。
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Header

from auth import current_user
from db import connect, rows_to_list
from locks import owner_name

router = APIRouter(prefix="/api/history", tags=["history"])

CASE_LABEL = "signboard-03 关闭窗侧屏案"


def record_history(
    entity_kind: str,
    entity_id: int,
    action: str,
    detail: str,
    actor: str,
) -> None:
    """独立事务落痕：即便主写事务整笔回滚，痕迹也必须保留。"""
    conn = connect()
    try:
        conn.execute(
            """
            INSERT INTO change_history(entity_kind,entity_id,action,detail,actor,created_at)
            VALUES(?,?,?,?,?,?)
            """,
            (entity_kind, int(entity_id or 0), action, detail, actor, time.time()),
        )
        conn.commit()
    finally:
        conn.close()


def record_contention(
    *,
    lock_key: str,
    contender: str,
    winner: str | None,
    screen_id: int | None = None,
    window_id: int | None = None,
    scope: str = "publish",
) -> None:
    """第一段·争用：两个会话撞上同一把互斥锁。"""
    target = window_id or screen_id or 0
    detail = (
        f"race_closed_window 争用[{scope}] lock={lock_key} "
        f"contender={contender} holder={owner_name(winner)}；{CASE_LABEL}"
    )
    record_history("publish_lock", target, "contention", detail, contender)


def record_loss(
    *,
    lock_key: str,
    loser: str,
    winner: str | None,
    screen_id: int | None = None,
    window_id: int | None = None,
    scope: str = "publish",
) -> None:
    """第二段·取舍：原子锁唯一裁定，败方 409 拒写、正式发布册零改。"""
    target = window_id or screen_id or 0
    detail = (
        f"取舍[{scope}]：败方 {loser} 抢 {lock_key} 失败（胜者={owner_name(winner)}），"
        f"整笔拒写，正式发布册零增零改，仅留争用痕；{CASE_LABEL}"
    )
    record_history("publish_lock", target, "contend_lost", detail, loser)


def record_window_denied(
    *,
    window_id: int,
    actor: str,
    summary: str,
    via: str,
    status: str,
) -> None:
    try:
        detail = (
            f"关闭窗（状态={status}）{via} 整笔拒写，正式发布册零增：{summary}；{CASE_LABEL}"
        )
        record_history("window", window_id, "publish_denied_closed_window", detail, actor)
    except Exception:  # noqa: BLE001 留痕失败不得掩盖拒写响应
        pass


@router.get("/contention")
def list_contention(limit: int = 100, authorization: str | None = Header(default=None)):
    current_user(authorization)
    lim = max(1, min(limit, 300))
    with connect() as conn:
        rows = rows_to_list(
            conn.execute(
                """
                SELECT * FROM change_history
                WHERE action LIKE '%contend%'
                   OR action LIKE '%race%'
                   OR action = 'contention'
                   OR detail LIKE '%race_closed_window%'
                ORDER BY id DESC
                LIMIT ?
                """,
                (lim,),
            ).fetchall()
        )
    return {"items": rows, "case": CASE_LABEL}


@router.get("")
def list_history(
    limit: int = 100,
    entity_kind: str | None = None,
    action: str | None = None,
    actor: str | None = None,
    authorization: str | None = Header(default=None),
):
    current_user(authorization)
    clauses: list[str] = []
    args: list = []
    if entity_kind:
        clauses.append("entity_kind=?")
        args.append(entity_kind)
    if action:
        clauses.append("action=?")
        args.append(action)
    if actor:
        clauses.append("actor=?")
        args.append(actor)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    lim = max(1, min(limit, 300))
    args.append(lim)
    with connect() as conn:
        rows = rows_to_list(
            conn.execute(
                f"SELECT * FROM change_history{where} ORDER BY id DESC LIMIT ?",
                tuple(args),
            ).fetchall()
        )
    return {"items": rows}
