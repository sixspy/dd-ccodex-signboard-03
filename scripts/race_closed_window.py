#!/usr/bin/env python3
"""signboard-03 · race_closed_window 并发双请求压锁工具。

对同一屏幕 + 同一时段窗并发发起两个正式发布请求，验证“同时段窗发布互斥”：
临界区重叠时恰好一成一败，败方 409、正式发布册零改，只在变更历史留争用痕。

用法：
    python scripts/race_closed_window.py --base http://127.0.0.1:8030 \
        --screen 2 --playlist 2 --window 1 --rounds 5

说明：短临界区下，两个请求也可能在锁外串行错开（此时两笔都 200，属于正常
串行发布，并非双写）。脚本会如实打印每轮状态码；多轮 + 8 连发来稳定观察
409 败方与争用痕。原子锁的确定性单测见 tests/feat_win_closed_race.py。
"""
from __future__ import annotations

import argparse
import threading

import httpx


def login(base: str, username: str, password: str) -> str:
    r = httpx.post(
        base + "/api/auth/login",
        json={"username": username, "password": password},
        timeout=10,
    )
    r.raise_for_status()
    return r.json()["token"]


def dual_once(base, token_a, token_b, payload, tag):
    barrier = threading.Barrier(2)
    out = []
    lock = threading.Lock()

    def fire(who, token):
        body = dict(payload)
        body["summary"] = f"race-{tag}-{who}"
        barrier.wait()
        r = httpx.post(
            base + "/api/publish/official",
            headers={"Authorization": f"Bearer {token}"},
            json=body,
            timeout=20,
        )
        with lock:
            out.append((who, r.status_code))

    ts = [
        threading.Thread(target=fire, args=("a", token_a)),
        threading.Thread(target=fire, args=("b", token_b)),
    ]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return sorted(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8030")
    ap.add_argument("--screen", type=int, default=2)
    ap.add_argument("--playlist", type=int, default=2)
    ap.add_argument("--window", type=int, default=1)
    ap.add_argument("--rounds", type=int, default=5)
    args = ap.parse_args()

    wt = login(args.base, "writer", "writer123")
    at = login(args.base, "admin", "admin123")
    payload = {"screen_id": args.screen, "playlist_id": args.playlist, "window_id": args.window}

    losers = 0
    for k in range(args.rounds):
        codes = dual_once(args.base, wt, at, payload, f"cli{k}")
        n409 = sum(1 for _, c in codes if c == 409)
        losers += n409
        print(f"dual round {k + 1}: {codes}" + ("  <- 败方 409" if n409 else "  (锁外串行)"))

    # 8 连发稳定制造重叠败方
    bar = threading.Barrier(8)
    codes: list[int] = []
    clock = threading.Lock()

    def burst(i):
        bar.wait()
        token = wt if i % 2 == 0 else at
        r = httpx.post(
            args.base + "/api/publish/official",
            headers={"Authorization": f"Bearer {token}"},
            json={**payload, "summary": f"race-burst-{i}"},
            timeout=20,
        )
        with clock:
            codes.append(r.status_code)

    ts = [threading.Thread(target=burst, args=(i,)) for i in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    w = codes.count(200)
    l = codes.count(409)
    losers += l
    print(f"burst x8: 200={w} 409={l} other={8 - w - l}")

    h = {"Authorization": f"Bearer {wt}"}
    traces = httpx.get(args.base + "/api/history/contention?limit=50", headers=h, timeout=10).json()
    print(f"contention traces available: {len(traces.get('items', []))}")
    print(f"TOTAL losers observed this run: {losers}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
