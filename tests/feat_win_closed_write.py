"""signboard-03 · 失败测甲（写口）。

案名：关闭窗侧屏案。

复现事故甲：已关闭时段窗 ``win_closed`` 仍被挂到大堂侧屏正式发布，正式发布册
被插入。正确性口径（甲/乙不得混用，但两条写路径各自必须成立）：

* 甲路径 ``POST /api/publish/official``：关闭窗整笔拒写，正式发布册零增，
  且不得偷偷改写影子区；
* 乙路径 ``POST /api/publish/shadow``：关闭窗“只许”写影子草案，正式区零改，
  窗重开后原子升正；
* 发布必须在“同一事务”内联查时段状态（跨表账实），不允许 check-then-insert
  的脱钩写法。

本文件只盯写口（publish / windows 写事务）。对账绿在
``feat_closed_eval_ghost.py``（求值服务），争用锁绿在
``feat_win_closed_race.py``。
"""
from __future__ import annotations

import inspect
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
import publish_svc  # noqa: E402
from app import app  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_db(monkeypatch):
    tmp = Path(tempfile.mkdtemp(prefix="sb03_write_"))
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


def _token(client: TestClient, username: str = "writer", password: str = "writer123") -> str:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


@pytest.fixture()
def auth(client):
    return {"Authorization": f"Bearer {_token(client)}"}


@pytest.fixture()
def refs(client, auth):
    screens = client.get("/api/screens", headers=auth).json()["items"]
    playlists = client.get("/api/playlists", headers=auth).json()["items"]
    windows = client.get("/api/windows", headers=auth).json()["items"]
    return {
        "side": next(s for s in screens if s["code"] == "scr_lobby_side"),
        "online": next(s for s in screens if s["code"] == "scr_lift_b3"),
        "playlist": next(p for p in playlists if p["code"] == "pl_lift_loop"),
        "win_closed": next(w for w in windows if w["code"] == "win_closed"),
        "win_workday": next(w for w in windows if w["code"] == "win_workday"),
    }


def _official_count(screen_id: int | None = None) -> int:
    sql = "SELECT COUNT(*) c FROM publications WHERE official=1"
    args: tuple = ()
    if screen_id is not None:
        sql += " AND screen_id=?"
        args = (screen_id,)
    with db.connect() as conn:
        return conn.execute(sql, args).fetchone()["c"]


def _closed_window_official_rows() -> int:
    """账实互斥红线：正式发布册里不得有“指向非开放时段窗”的新增行。"""
    with db.connect() as conn:
        return conn.execute(
            """
            SELECT COUNT(*) c
            FROM publications p JOIN time_windows w ON w.id = p.window_id
            WHERE p.official = 1 AND w.status != 'open'
            """
        ).fetchone()["c"]


# ---------------------------------------------------------------------------
# 甲路径：关闭窗正式发布整笔拒写、正式册零增
# ---------------------------------------------------------------------------

def test_jia_closed_window_official_publish_rejected_zero_increase(client, auth, refs):
    before_all = _official_count()
    before_side = _official_count(refs["side"]["id"])
    assert _closed_window_official_rows() == 0  # 种子本身不得带账实冲突

    r = client.post(
        "/api/publish/official",
        headers=auth,
        json={
            "screen_id": refs["side"]["id"],
            "playlist_id": refs["playlist"]["id"],
            "window_id": refs["win_closed"]["id"],
            "summary": "事故复现：已关闭窗挂大堂侧屏",
        },
    )

    # 必须拒写（409 策略冲突；放宽接受 400/403/423，但绝不能 2xx）
    assert r.status_code in (400, 403, 409, 423), r.text
    assert r.status_code != 200

    # 正式发布册零增（全局 + 该屏），且不得出现关闭窗正式行
    assert _official_count() == before_all
    assert _official_count(refs["side"]["id"]) == before_side
    assert _closed_window_official_rows() == 0

    # 甲路径整笔拒写：不得“明拒暗写”影子草案
    with db.connect() as conn:
        shadows = conn.execute(
            "SELECT COUNT(*) c FROM publish_shadows WHERE window_id=?",
            (refs["win_closed"]["id"],),
        ).fetchone()["c"]
    assert shadows == 0, "甲路径拒写时不得夹带影子写入（两边不得混用）"


def test_jia_closed_window_cannot_be_promoted_from_shadow(client, auth, refs):
    """即便先有影子，窗仍关闭时升正也必须整笔拒写。"""
    # 直接落一条 open 影子（绕过乙路径接口本身是否放行的争议）
    with db.connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO publish_shadows(screen_id,playlist_id,window_id,layout_id,
                                        summary,status,created_at,created_by)
            VALUES(?,?,?,NULL,?,'open',?,?)
            """,
            (
                refs["side"]["id"],
                refs["playlist"]["id"],
                refs["win_closed"]["id"],
                "关闭窗影子",
                0.0,
                "writer",
            ),
        )
        sid = cur.lastrowid
        conn.commit()

    before = _official_count(refs["side"]["id"])
    r = client.post(f"/api/publish/shadow/{sid}/promote", headers=auth, json={})
    assert r.status_code in (400, 403, 409, 423), r.text
    assert _official_count(refs["side"]["id"]) == before
    with db.connect() as conn:
        assert conn.execute(
            "SELECT status FROM publish_shadows WHERE id=?", (sid,)
        ).fetchone()["status"] == "open"


# ---------------------------------------------------------------------------
# 乙路径：关闭窗只许影子草案，正式零改，重开后升正
# ---------------------------------------------------------------------------

def test_yi_closed_window_allows_shadow_draft_then_reopen_promotes(client, auth, refs):
    # scr_lobby_side 在线且无种子正式发布，升正后正式册才会“新增一条”
    target = refs["side"]
    before_official = _official_count(target["id"])

    sh = client.post(
        "/api/publish/shadow",
        headers=auth,
        json={
            "screen_id": target["id"],
            "playlist_id": refs["playlist"]["id"],
            "window_id": refs["win_closed"]["id"],
            "summary": "关闭窗期间只落影子草案",
        },
    )
    assert sh.status_code == 200, sh.text
    sid = sh.json()["id"]

    # 影子可查，正式区零改
    shadows = client.get("/api/publish/shadows", headers=auth).json()["items"]
    assert any(s["id"] == sid and s["status"] == "open" for s in shadows)
    assert _official_count(target["id"]) == before_official

    # 窗未重开：升正仍被拒，正式依旧零改
    blocked = client.post(f"/api/publish/shadow/{sid}/promote", headers=auth, json={})
    assert blocked.status_code in (400, 403, 409, 423), blocked.text
    assert _official_count(target["id"]) == before_official

    # 时段窗重开
    op = client.patch(
        f"/api/windows/{refs['win_closed']['id']}",
        headers=auth,
        json={"status": "open"},
    )
    assert op.status_code == 200, op.text

    pr = client.post(f"/api/publish/shadow/{sid}/promote", headers=auth, json={})
    assert pr.status_code == 200, pr.text
    assert pr.json().get("path") in ("shadow_promote", "official")

    # 重开升正后正式册恰好多一条，且指向现已 open 的同一时段窗
    assert _official_count(target["id"]) == before_official + 1
    with db.connect() as conn:
        row = conn.execute(
            """
            SELECT p.*, w.status wstatus FROM publications p
            JOIN time_windows w ON w.id = p.window_id
            WHERE p.screen_id=? AND p.official=1
            """,
            (target["id"],),
        ).fetchone()
        sh_row = conn.execute(
            "SELECT status FROM publish_shadows WHERE id=?", (sid,)
        ).fetchone()
    assert row is not None and row["window_id"] == refs["win_closed"]["id"]
    assert row["wstatus"] == "open"
    assert sh_row["status"] == "promoted"


# ---------------------------------------------------------------------------
# 同事务跨表账实：写事务内必须联查/锁定时段状态，杜绝 check-then-insert 脱钩
# ---------------------------------------------------------------------------

def test_publish_write_joins_window_status_inside_transaction():
    src_publish = inspect.getsource(publish_svc)
    import db as db_mod

    src_db = inspect.getsource(db_mod)
    # 必须存在立即写事务原语，并在发布写口被使用（同一事务内复核时段状态）
    assert "BEGIN IMMEDIATE" in src_db, "db 层缺少 BEGIN IMMEDIATE 同事务写原语"
    assert "immediate_tx" in src_publish, "发布写口未在同事务内联查时段状态"
    # 关闭窗判定必须仍在写口被调用（不能只靠前端角标）
    assert "assert_window_open" in src_publish
