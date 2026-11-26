"""时段窗。

signboard-03：时段页状态必须与发布册对账，不能脱节。列表联查每个窗当前挂了
多少条正式发布、挂在哪些屏，并给出 ledger_state（账实状态）。PATCH 状态时
持有与发布写口相同的 ``window:{id}`` 互斥锁，保证“关窗”与“发布”不并发穿仓。
"""
from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException

from audit_svc import write_history
from auth import current_user, require_writer
from db import connect, rows_to_list
from locks import LockBusy, new_owner, release, acquire
from validators import (
    hm_to_min,
    require_code,
    require_hm,
    require_title,
    require_weekdays,
    require_window_status,
)

router = APIRouter(prefix="/api/windows", tags=["windows"])


def _ledger_map(conn) -> dict[int, dict]:
    rows = conn.execute(
        """
        SELECT w.id AS wid,
               COUNT(p.id) AS cnt,
               GROUP_CONCAT(s.code) AS screen_codes,
               GROUP_CONCAT(s.title) AS screen_titles
        FROM time_windows w
        LEFT JOIN publications p
          ON p.window_id = w.id AND p.official = 1 AND p.status = 'published'
        LEFT JOIN screens s ON s.id = p.screen_id
        GROUP BY w.id
        """
    ).fetchall()
    out: dict[int, dict] = {}
    for r in rows:
        codes = [c for c in (r["screen_codes"] or "").split(",") if c]
        titles = [t for t in (r["screen_titles"] or "").split(",") if t]
        out[r["wid"]] = {
            "official_pub_count": r["cnt"],
            "bound_screen_codes": codes,
            "bound_screen_titles": titles,
        }
    return out


def _ledger_state(status: str, count: int) -> str:
    if count > 0 and status != "open":
        return "conflict_closed_with_official"  # 账上有正式发布、窗却关着（账实冲突）
    if count > 0 and status == "open":
        return "on_book"
    if count == 0 and status != "open":
        return "closed_clear"
    return "idle_open"


@router.get("")
def list_windows(authorization: str | None = Header(default=None)):
    current_user(authorization)
    with connect() as conn:
        rows = rows_to_list(conn.execute("SELECT * FROM time_windows ORDER BY id").fetchall())
        ledger = _ledger_map(conn)
    for r in rows:
        r["span_min"] = (hm_to_min(r["end_hm"]) - hm_to_min(r["start_hm"])) % (24 * 60)
        info = ledger.get(r["id"], {"official_pub_count": 0, "bound_screen_codes": [], "bound_screen_titles": []})
        r.update(info)
        r["ledger_state"] = _ledger_state(r["status"], r["official_pub_count"])
        r["ledger_conflict"] = r["ledger_state"] == "conflict_closed_with_official"
    return {"items": rows}


@router.post("")
def create_window(body: dict, authorization: str | None = Header(default=None)):
    user = current_user(authorization)
    require_writer(user)
    code = require_code(body.get("code"), "时段编码")
    title = require_title(body.get("title"), "时段标题")
    start_hm = require_hm(body.get("start_hm"), "开始时刻")
    end_hm = require_hm(body.get("end_hm"), "结束时刻")
    weekdays = require_weekdays(body.get("weekdays") or "1,2,3,4,5")
    status = require_window_status(body.get("status") or "open")
    with connect() as conn:
        try:
            cur = conn.execute(
                "INSERT INTO time_windows(code,title,start_hm,end_hm,weekdays,status,note) VALUES(?,?,?,?,?,?,?)",
                (code, title, start_hm, end_hm, weekdays, status, body.get("note") or ""),
            )
            wid = cur.lastrowid
            conn.commit()
        except Exception as exc:
            raise HTTPException(409, f"时段编码冲突: {exc}") from exc
    write_history("window", wid, "create", f"创建时段窗 {code}", user["username"])
    return {"id": wid, "code": code}


@router.patch("/{window_id}")
def patch_window(window_id: int, body: dict, authorization: str | None = Header(default=None)):
    user = current_user(authorization)
    require_writer(user)
    owner = new_owner(user["username"])
    lock_key = f"window:{window_id}"
    try:
        acquire(lock_key, owner)
    except LockBusy:
        # 当班封死/正在发布临界区：偏航（改状态）拒写
        raise

    try:
        with connect() as conn:
            row = conn.execute("SELECT * FROM time_windows WHERE id=?", (window_id,)).fetchone()
            if not row:
                raise HTTPException(404, "时段窗不存在")
            status = require_window_status(body.get("status", row["status"]))
            title = require_title(body.get("title", row["title"]), "时段标题")
            conn.execute(
                "UPDATE time_windows SET title=?, status=? WHERE id=?",
                (title, status, window_id),
            )
            bound = conn.execute(
                "SELECT COUNT(*) c FROM publications WHERE window_id=? AND official=1 AND status='published'",
                (window_id,),
            ).fetchone()["c"]
            conn.commit()
        note = f"时段状态={status}"
        if status != "open" and bound:
            note += f"；关窗时仍有 {bound} 条正式发布在册，求值将黑屏（账实冲突待处理）"
        write_history("window", window_id, "patch", note, user["username"])
        return {"ok": True, "status": status, "official_bound": bound}
    finally:
        release(lock_key, owner)
