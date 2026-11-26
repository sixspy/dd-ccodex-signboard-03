"""signboard-03 · 失败测乙（求值 / 对账绿，异服务）。

案名：关闭窗侧屏案。

复现事故乙：时段窗已是 closed，在线求值在该窗覆盖的时刻（含把日间窗临时
关闭后的日间时刻 10:00）仍吐出清单条目（“假绿”）。求值必须与正式发布册、
时段状态同源联查：窗一关闭，求值立即无单可播；窗重开后，求值命中的就是
发布/升正后的同一条正式发布（publication_id / version 一致）。

对账绿落在求值服务 ``evaluate_svc``，与写口服务 ``publish_svc`` 异服务，
不允许靠发布口单点改动“顺便”把本测救绿。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend"))

import db  # noqa: E402
from app import app  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_db(monkeypatch):
    tmp = Path(tempfile.mkdtemp(prefix="sb03_eval_"))
    db_file = tmp / "app.db"
    monkeypatch.setattr(db, "DB_PATH", db_file)
    monkeypatch.setattr(db, "DATA", tmp)
    if db_file.exists():
        db_file.unlink()
    db.init_db()
    yield


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def auth(client):
    r = client.post("/api/auth/login", json={"username": "writer", "password": "writer123"})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _refs(client, auth):
    screens = client.get("/api/screens", headers=auth).json()["items"]
    playlists = client.get("/api/playlists", headers=auth).json()["items"]
    windows = client.get("/api/windows", headers=auth).json()["items"]
    return {
        "side": next(s for s in screens if s["code"] == "scr_lobby_side"),
        "playlist": next(p for p in playlists if p["code"] == "pl_lift_loop"),
        "win_workday": next(w for w in windows if w["code"] == "win_workday"),
        "win_closed": next(w for w in windows if w["code"] == "win_closed"),
    }


def _eval(client, auth, screen_id, hm, weekday="1"):
    r = client.post(
        "/api/evaluate/screen",
        headers=auth,
        json={"screen_id": screen_id, "now_hm": hm, "weekday": weekday},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _item_count(result: dict) -> int:
    play = result.get("play")
    if not play:
        return 0
    return len(play.get("items") or [])


def test_closing_daytime_window_makes_daytime_eval_dark(client, auth):
    """日间窗在 10:00 前被关闭 → 10:00 求值不得再吐清单（事故“日间误播”）。"""
    refs = _refs(client, auth)
    pub = client.post(
        "/api/publish/official",
        headers=auth,
        json={
            "screen_id": refs["side"]["id"],
            "playlist_id": refs["playlist"]["id"],
            "window_id": refs["win_workday"]["id"],
            "summary": "日间窗正式发布",
        },
    )
    assert pub.status_code == 200, pub.text
    pub_body = pub.json()

    before = _eval(client, auth, refs["side"]["id"], "10:00", "1")
    assert before["source"] == "publication"
    assert _item_count(before) > 0  # 开窗时确实在播

    closed = client.patch(
        f"/api/windows/{refs['win_workday']['id']}",
        headers=auth,
        json={"status": "closed"},
    )
    assert closed.status_code == 200, closed.text

    after = _eval(client, auth, refs["side"]["id"], "10:00", "1")
    assert _item_count(after) == 0, f"关闭窗仍吐出清单假绿: {after}"
    assert after.get("play") is None
    assert after.get("window_status") == "closed" or after.get("blocked") is True
    reason = str(after.get("reason") or "")
    assert "关闭" in reason or after.get("blocked") is True

    # 重开后恢复，且与发布口返回的版本同源
    reopened = client.patch(
        f"/api/windows/{refs['win_workday']['id']}",
        headers=auth,
        json={"status": "open"},
    )
    assert reopened.status_code == 200
    again = _eval(client, auth, refs["side"]["id"], "10:00", "1")
    assert _item_count(again) > 0
    assert again.get("version") == pub_body["version"]
    if "publication_id" in again:
        assert again["publication_id"] == pub_body["id"]


def test_seeded_accident_row_on_win_closed_has_no_eval_ghost(client, auth):
    """事故行：正式发布直接指向 win_closed（00:00-06:00），03:00 求值不得假绿。"""
    refs = _refs(client, auth)
    with db.connect() as conn:
        conn.execute("DELETE FROM publications WHERE screen_id=? AND official=1", (refs["side"]["id"],))
        conn.execute(
            """
            INSERT INTO publications(screen_id,playlist_id,window_id,layout_id,version,
                                      summary,status,official,published_at,published_by)
            VALUES(?,?,?,NULL,9,'关闭窗侧屏事故行','published',1,?,?)
            """,
            (refs["side"]["id"], refs["playlist"]["id"], refs["win_closed"]["id"], 1.0, "admin"),
        )
        conn.commit()

    ghost = _eval(client, auth, refs["side"]["id"], "03:00", "1")
    assert _item_count(ghost) == 0, f"win_closed 时段内仍假绿: {ghost}"
    assert ghost.get("play") is None
    assert ghost.get("window_status") == "closed" or ghost.get("blocked") is True


def test_eval_reconcile_reports_ledger_window_conflict(client, auth):
    """对账总览（异服务只读口）必须标出“正式册指向关闭窗”的账实冲突。"""
    refs = _refs(client, auth)
    # 造一条账实冲突：正式发布指向关闭窗
    with db.connect() as conn:
        conn.execute("DELETE FROM publications WHERE screen_id=? AND official=1", (refs["side"]["id"],))
        conn.execute(
            """
            INSERT INTO publications(screen_id,playlist_id,window_id,layout_id,version,
                                      summary,status,official,published_at,published_by)
            VALUES(?,?,?,NULL,2,'账实冲突行','published',1,?,?)
            """,
            (refs["side"]["id"], refs["playlist"]["id"], refs["win_closed"]["id"], 1.0, "admin"),
        )
        conn.commit()

    r = client.get("/api/evaluate/reconcile", headers=auth)
    assert r.status_code == 200, r.text
    body = r.json()
    items = body.get("items") if isinstance(body, dict) else body
    assert isinstance(items, list) and items
    mine = next((x for x in items if x.get("screen_id") == refs["side"]["id"]), None)
    assert mine is not None, "对账总览缺少该屏"
    # 至少有一种显式冲突/不可播标记
    assert (
        mine.get("ledger_conflict") is True
        or mine.get("on_air") is False and mine.get("window_status") == "closed"
        or mine.get("closed_window_bound") is True
    ), mine
