"""在线求值：某屏此刻应播什么。

signboard-03：求值必须与正式发布册、时段窗状态同源联查。时段窗一旦 closed /
paused，即便窗的钟点区间覆盖当前时刻、即便正式册里因事故/历史原因仍挂着指向
该窗的正式行，求值也必须无单可播（不得吐清单“假绿”）。窗重开后，求值命中的
就是发布/升正后的同一条 publications 行（publication_id / version 同源）。
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Header, HTTPException

from auth import current_user
from db import connect, rows_to_list
from validators import require_hm, require_positive_int, window_covers

router = APIRouter(prefix="/api/evaluate", tags=["evaluate"])

_STATUS_LABEL = {"closed": "已关闭", "paused": "已暂停", "open": "开放中"}


def _window_block(window: dict) -> str | None:
    if window["status"] != "open":
        label = _STATUS_LABEL.get(window["status"], "未开放")
        return f"时段窗{label}，禁止上屏"
    return None


@router.get("/reconcile")
def reconcile(
    now_hm: str | None = None,
    weekday: str | None = None,
    authorization: str | None = Header(default=None),
):
    """对账总览（与写口异服务的“对账绿”）。

    逐屏联查正式发布册 + 时段窗，标出账实冲突：正式册仍有 published 行、但其
    时段窗已非 open（closed_window_bound / ledger_conflict）。给了 now_hm 时
    额外计算此刻是否真的 on_air。
    """
    current_user(authorization)
    hm = require_hm(now_hm, "对账时刻") if now_hm else None
    wd = str(weekday) if weekday else None
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT s.id screen_id, s.code screen_code, s.title screen_title,
                   s.status screen_status,
                   p.id publication_id, p.version version, p.window_id,
                   w.code window_code, w.status window_status,
                   w.start_hm start_hm, w.end_hm end_hm, w.weekdays weekdays
            FROM screens s
            LEFT JOIN publications p
              ON p.screen_id = s.id AND p.official = 1 AND p.status = 'published'
            LEFT JOIN time_windows w ON w.id = p.window_id
            ORDER BY s.id
            """
        ).fetchall()

    items: list[dict] = []
    conflicts = 0
    for r in rows:
        d = dict(r)
        has_pub = d["publication_id"] is not None
        ws = d["window_status"]
        closed_bound = bool(has_pub and ws and ws != "open")
        d["has_official"] = has_pub
        d["closed_window_bound"] = closed_bound
        d["ledger_conflict"] = closed_bound
        if closed_bound:
            conflicts += 1

        on_air = False
        reason = "无正式发布" if not has_pub else None
        if has_pub:
            block = _window_block({"status": ws}) if ws else "时段窗缺失"
            if block:
                reason = block
            elif hm and wd:
                if wd not in set((d["weekdays"] or "").split(",")):
                    reason = "非开放星期"
                elif not window_covers(d["start_hm"], d["end_hm"], hm):
                    reason = "不在时段窗内"
                else:
                    on_air = True
                    reason = None
        d["on_air"] = on_air
        d["reason"] = reason
        items.append(d)

    return {
        "items": items,
        "conflicts": conflicts,
        "case": "signboard-03 关闭窗侧屏案",
    }


@router.post("/screen")
def evaluate_screen(body: dict, authorization: str | None = Header(default=None)):
    current_user(authorization)
    screen_id = require_positive_int(body.get("screen_id"), "屏幕编号")
    now_hm = require_hm(body.get("now_hm") or datetime.now().strftime("%H:%M"), "求值时刻")
    weekday = str(body.get("weekday") or datetime.now().isoweekday())
    with connect() as conn:
        screen = conn.execute("SELECT * FROM screens WHERE id=?", (screen_id,)).fetchone()
        if not screen:
            raise HTTPException(404, "屏幕不存在")
        ov = conn.execute(
            "SELECT * FROM overrides WHERE screen_id=? AND official=1 AND active=1 ORDER BY id DESC LIMIT 1",
            (screen_id,),
        ).fetchone()
        if ov:
            result = {
                "source": "override",
                "effect": ov["effect"],
                "playlist_id": ov["playlist_id"],
                "asset_id": ov["asset_id"],
                "now_hm": now_hm,
            }
            if ov["effect"] == "force_blank":
                result["play"] = None
            elif ov["effect"] == "force_asset" and ov["asset_id"]:
                asset = conn.execute("SELECT * FROM assets WHERE id=?", (ov["asset_id"],)).fetchone()
                result["play"] = {"kind": "asset", "asset": dict(asset) if asset else None}
            elif ov["effect"] == "force_playlist" and ov["playlist_id"]:
                items = rows_to_list(
                    conn.execute(
                        "SELECT * FROM playlist_items WHERE playlist_id=? ORDER BY seq",
                        (ov["playlist_id"],),
                    ).fetchall()
                )
                result["play"] = {"kind": "playlist", "items": items}
            return result
        pub = conn.execute(
            "SELECT * FROM publications WHERE screen_id=? AND official=1 AND status='published'",
            (screen_id,),
        ).fetchone()
        if not pub:
            return {"source": "empty", "play": None, "now_hm": now_hm, "reason": "无正式发布"}
        window = conn.execute(
            "SELECT * FROM time_windows WHERE id=?",
            (pub["window_id"],),
        ).fetchone()
        base = {
            "source": "publication",
            "publication_id": pub["id"],
            "version": pub["version"],
            "playlist_id": pub["playlist_id"],
            "window_id": pub["window_id"],
            "window_status": window["status"] if window else None,
            "window_code": window["code"] if window else None,
            "now_hm": now_hm,
        }
        if not window:
            return {
                **base,
                "play": None,
                "blocked": True,
                "on_air": False,
                "reason": "发布指向的时段窗不存在",
            }
        # signboard-03 核心闸：窗非 open 一律不播，哪怕钟点/星期落在区间内
        block = _window_block(dict(window))
        if block:
            return {
                **base,
                "play": None,
                "items": [],
                "blocked": True,
                "on_air": False,
                "should_play": False,
                "playing": False,
                "reason": block,
            }
        if weekday not in set((window["weekdays"] or "").split(",")):
            return {**base, "play": None, "on_air": False, "should_play": False,
                    "playing": False, "blocked": False, "reason": "非开放星期"}
        if not window_covers(window["start_hm"], window["end_hm"], now_hm):
            return {**base, "play": None, "on_air": False, "should_play": False,
                    "playing": False, "blocked": False, "reason": "不在时段窗内"}
        items = rows_to_list(
            conn.execute(
                """
                SELECT i.*, a.code asset_code, a.title asset_title, a.kind
                FROM playlist_items i JOIN assets a ON a.id=i.asset_id
                WHERE i.playlist_id=? ORDER BY i.seq
                """,
                (pub["playlist_id"],),
            ).fetchall()
        )
        return {
            **base,
            "blocked": False,
            "on_air": True,
            "should_play": True,
            "playing": True,
            "play": {"kind": "playlist", "items": items},
        }
