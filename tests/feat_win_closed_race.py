"""signboard-03 · 争用失败测（双会话抢“同时段窗发布互斥”）。

案名：关闭窗侧屏案。

复现事故争用：两把会话并发对“同一屏幕 + 同一时段窗”发起正式发布，旧锁是
check-then-upsert 的非原子实现，ON CONFLICT 还会覆盖 holder，于是无锁双成
（甚至 N 发 N 成），败方也不留任何争用痕。

合入门槛：

* 并发双请求 ``race_closed_window`` 压锁：恰好一成一败，败方 409、正式区零改；
* 每轮版本只 +1（不允许双写各升一版）；
* 落败会话只留“争用痕”（change_history 可查 race/contend 记录），无正式写入。

为得到真实并行，本文件起进程内 uvicorn，用 httpx + Barrier 打并发双请求。
"""
from __future__ import annotations

import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend"))

import db  # noqa: E402
import publish_svc  # noqa: E402
from app import app  # noqa: E402


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="module")
def live():
    tmp = Path(tempfile.mkdtemp(prefix="sb03_race_live_"))
    old_path, old_data = db.DB_PATH, db.DATA
    db.DB_PATH = tmp / "race.db"
    db.DATA = tmp
    if db.DB_PATH.exists():
        db.DB_PATH.unlink()
    db.init_db()

    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(80):
        try:
            r = httpx.get(base + "/api/health", timeout=1)
            if r.status_code == 200:
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.1)
    else:  # pragma: no cover
        raise RuntimeError("uvicorn 测试服务器未就绪")

    yield base

    publish_svc.PRE_LOCK_BARRIER = None
    publish_svc.POST_LOCK_HOLD_SEC = 0.0
    server.should_exit = True
    thread.join(timeout=10)
    db.DB_PATH, db.DATA = old_path, old_data


def _login(base: str, username: str, password: str) -> str:
    r = httpx.post(
        base + "/api/auth/login",
        json={"username": username, "password": password},
        timeout=5,
    )
    assert r.status_code == 200, r.text
    return r.json()["token"]


@pytest.fixture(scope="module")
def tokens(live):
    return {
        "writer": _login(live, "writer", "writer123"),
        "admin": _login(live, "admin", "admin123"),
    }


@pytest.fixture(scope="module")
def payload(live, tokens):
    h = {"Authorization": f"Bearer {tokens['writer']}"}
    screens = httpx.get(live + "/api/screens", headers=h, timeout=5).json()["items"]
    playlists = httpx.get(live + "/api/playlists", headers=h, timeout=5).json()["items"]
    windows = httpx.get(live + "/api/windows", headers=h, timeout=5).json()["items"]
    side = next(s for s in screens if s["code"] == "scr_lobby_side")
    pl = next(p for p in playlists if p["code"] == "pl_lift_loop")
    win = next(w for w in windows if w["code"] == "win_workday")  # 开放窗，排除状态闸干扰
    return {
        "screen_id": side["id"],
        "playlist_id": pl["id"],
        "window_id": win["id"],
    }


def race_closed_window(base_url, token_a, token_b, base_payload, round_tag):
    """并发双请求压同一把发布互斥锁，返回 [(who, status_code, body), ...]。

    通过 publish_svc.PRE_LOCK_BARRIER 在服务端抢锁前再对齐一次，排除“两个短
    临界区请求恰好串行错开、于是都成功”的时序偶然性，确定性打出双会话竞态。
    """
    server_barrier = threading.Barrier(2)
    publish_svc.PRE_LOCK_BARRIER = server_barrier
    publish_svc.POST_LOCK_HOLD_SEC = 0.4
    barrier = threading.Barrier(2)
    outcomes: list[tuple[str, int, dict]] = []
    olock = threading.Lock()

    def fire(who, token):
        body = dict(base_payload)
        body["summary"] = f"race-{round_tag}-{who}-争用发布"
        headers = {"Authorization": f"Bearer {token}"}
        barrier.wait()
        try:
            r = httpx.post(
                base_url + "/api/publish/official",
                headers=headers,
                json=body,
                timeout=15,
            )
            try:
                parsed = r.json()
            except Exception:  # noqa: BLE001
                parsed = {"raw": r.text}
            code = r.status_code
        except Exception as e:  # noqa: BLE001
            code, parsed = -1, {"error": repr(e)}
        with olock:
            outcomes.append((who, code, parsed))

    ta = threading.Thread(target=fire, args=("a", token_a))
    tb = threading.Thread(target=fire, args=("b", token_b))
    ta.start()
    tb.start()
    ta.join(timeout=30)
    tb.join(timeout=30)
    publish_svc.PRE_LOCK_BARRIER = None
    publish_svc.POST_LOCK_HOLD_SEC = 0.0
    assert not ta.is_alive() and not tb.is_alive(), "并发请求超时未结束"
    return sorted(outcomes, key=lambda x: x[0])


def _official_row(screen_id):
    with db.connect() as conn:
        return conn.execute(
            "SELECT * FROM publications WHERE screen_id=? AND official=1",
            (screen_id,),
        ).fetchone()


def _contention_traces(base_url, token):
    r = httpx.get(
        base_url + "/api/history?limit=300",
        headers={"Authorization": f"Bearer {token}"},
        timeout=5,
    )
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    traces = []
    for it in items:
        action = str(it.get("action") or "")
        detail = str(it.get("detail") or "")
        kind = str(it.get("entity_kind") or "")
        if (
            "contend" in action
            or "race" in action
            or "争用" in detail
            or "race_closed_window" in detail
            or (kind == "publish_lock" and ("lost" in action or "busy" in action))
        ):
            traces.append(it)
    return traces


def test_race_closed_window(live, tokens, payload):
    screen_id = payload["screen_id"]
    rounds = 5
    for k in range(rounds):
        row_before = _official_row(screen_id)
        version_before = row_before["version"] if row_before else 0

        outcomes = race_closed_window(
            live, tokens["writer"], tokens["admin"], payload, f"r{k}"
        )
        codes = [code for _, code, _ in outcomes]
        wins = [o for o in outcomes if o[1] == 200]
        losses = [o for o in outcomes if o[1] != 200]

        assert len(wins) == 1, f"第{k}轮未出现唯一胜者: {codes} {outcomes}"
        assert len(losses) == 1, f"第{k}轮应有一个败方: {codes}"
        assert losses[0][1] == 409, f"败方应 409 锁冲突，实际 {losses[0][1]}: {losses[0][2]}"

        row_after = _official_row(screen_id)
        assert row_after is not None
        assert row_after["version"] == version_before + 1, (
            f"第{k}轮版本应只 +1：{version_before} -> {row_after['version']}"
        )

    traces = _contention_traces(live, tokens["writer"])
    assert len(traces) >= rounds, f"败方未留足争用痕: {len(traces)}"
    actors = {t.get("actor") for t in traces}
    assert actors & {"writer", "admin"}, traces[:2]


def test_race_same_account_double_session_is_still_exclusive(live, tokens, payload):
    """同一账号两个并发会话也必须互斥（owner 按请求唯一，不能只认用户名重入）。"""
    same = _login(live, "writer", "writer123")
    outcomes = race_closed_window(live, same, same, payload, "same")
    codes = sorted(code for _, code, _ in outcomes)
    assert codes.count(200) == 1, outcomes
    assert any(c == 409 for c in codes), outcomes

    traces = _contention_traces(live, same)
    assert traces, "同账号落败会话也必须留争用痕"


def test_lock_primitive_atomic_single_winner(live):
    """锁原语本身：N 个异 owner 并发 acquire 同一 key，仅一个成功。"""
    from locks import acquire

    key = "race_closed_window:primitive"
    n = 8
    barrier = threading.Barrier(n)
    winners: list[str] = []
    errors: list[Exception] = []
    wlock = threading.Lock()

    def one(i):
        owner = f"owner-{i}-{time.time_ns()}"
        barrier.wait()
        try:
            acquire(key, owner, ttl_sec=30)
            with wlock:
                winners.append(owner)
        except Exception as e:  # noqa: BLE001
            with wlock:
                errors.append(e)

    threads = [threading.Thread(target=one, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    assert len(winners) == 1, f"锁原语出现多个胜者: {winners}"
    assert len(errors) == n - 1

    # 清理胜者持有的锁，避免遗留 write_locks 行
    from locks import release as _release

    _release(key, winners[0])
