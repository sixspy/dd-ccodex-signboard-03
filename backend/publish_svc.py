"""发布上屏（甲：正式事务直写；乙：影子草案 → 窗开后原子升正）。

signboard-03「关闭窗侧屏案」铁律：时段窗状态非 open 时禁止写入正式发布。

* 甲路径 ``POST /official``：关闭窗整笔拒写（同事务回滚），正式发布册零增，
  也不夹带影子；
* 乙路径 ``POST /shadow``：关闭窗“只许”落影子草案（正式区零改），
  ``/shadow/{id}/promote`` 在窗仍关闭时拒升，窗重开后才原子落正式区；
* 发布在 ``BEGIN IMMEDIATE`` 同事务内联查时段状态（跨表账实），并叠加
  屏幕锁 + 时段窗锁；并发落败方 409、零正式改，只在历史服务留争用痕。
"""
from __future__ import annotations

import threading
import time

from fastapi import APIRouter, Header, HTTPException

from audit_svc import write_audit, write_history
from auth import current_user, require_writer
from db import connect, immediate_tx, rows_to_list
from history_svc import record_contention, record_loss, record_window_denied
from locks import LockBusy, acquire_many, new_owner, release
from policies import (
    WindowClosedError,
    assert_playlist_ready,
    assert_screen_online,
    assert_window_open,
)
from validators import require_positive_int, require_title

router = APIRouter(prefix="/api/publish", tags=["publish"])

# 压锁测试对齐点：生产恒为 None / 0。测试可塞入 threading.Barrier(2)，让两个
# 服务端工作线程在抢锁前对齐，并用 POST_LOCK_HOLD_SEC 让胜者持锁片刻，从而确定
# 性地打出“双会话同时抢同一把锁、一成一败”的竞态。
PRE_LOCK_BARRIER: threading.Barrier | None = None
POST_LOCK_HOLD_SEC: float = 0.0


def _wait_pre_lock_barrier() -> None:
    barrier = PRE_LOCK_BARRIER
    if barrier is None:
        return
    try:
        barrier.wait(timeout=15)
    except threading.BrokenBarrierError:
        pass


def _post_lock_hold() -> None:
    if POST_LOCK_HOLD_SEC and POST_LOCK_HOLD_SEC > 0:
        time.sleep(POST_LOCK_HOLD_SEC)


@router.get("/official")
def list_official(authorization: str | None = Header(default=None)):
    current_user(authorization)
    with connect() as conn:
        rows = rows_to_list(
            conn.execute(
                """
                SELECT p.*, s.code screen_code, s.title screen_title,
                       pl.code playlist_code, w.code window_code,
                       w.status window_status
                FROM publications p
                JOIN screens s ON s.id=p.screen_id
                JOIN playlists pl ON pl.id=p.playlist_id
                JOIN time_windows w ON w.id=p.window_id
                WHERE p.official=1
                ORDER BY p.id DESC
                """
            ).fetchall()
        )
    return {"items": rows}


@router.get("/shadows")
def list_shadows(authorization: str | None = Header(default=None)):
    current_user(authorization)
    with connect() as conn:
        rows = rows_to_list(
            conn.execute(
                """
                SELECT sh.*, s.code screen_code, pl.code playlist_code, w.code window_code,
                       w.status window_status
                FROM publish_shadows sh
                JOIN screens s ON s.id=sh.screen_id
                JOIN playlists pl ON pl.id=sh.playlist_id
                JOIN time_windows w ON w.id=sh.window_id
                ORDER BY sh.id DESC
                """
            ).fetchall()
        )
    return {"items": rows}


def _load_refs(conn, screen_id, playlist_id, window_id, *, require_window_open: bool = True):
    screen = conn.execute("SELECT * FROM screens WHERE id=?", (screen_id,)).fetchone()
    playlist = conn.execute("SELECT * FROM playlists WHERE id=?", (playlist_id,)).fetchone()
    window = conn.execute("SELECT * FROM time_windows WHERE id=?", (window_id,)).fetchone()
    if not screen or not playlist or not window:
        raise HTTPException(404, "屏幕/清单/时段窗不存在")
    assert_screen_online(screen["status"])
    assert_playlist_ready(playlist["status"])
    if require_window_open:
        # 必须在 BEGIN IMMEDIATE 事务内调用：此处读到的状态在提交前不会被它务改动
        assert_window_open(window["status"])
    return screen, playlist, window


def _publish_keys(screen_id: int, window_id: int) -> list[str]:
    # 屏幕键护 publications(screen_id, official) 单行换版；时段键护“同时段窗互斥”
    return [f"publish:{screen_id}", f"window:{window_id}"]


def _handle_lock_busy(busy: LockBusy, *, username, screen_id, window_id, summary, scope):
    # 留痕尽力而为：任何痕迹写入异常都不得掩盖 409 拒写本身
    try:
        record_contention(
            lock_key=busy.lock_key,
            contender=username,
            winner=busy.winner,
            screen_id=screen_id,
            window_id=window_id,
            scope=scope,
        )
        record_loss(
            lock_key=busy.lock_key,
            loser=username,
            winner=busy.winner,
            screen_id=screen_id,
            window_id=window_id,
            scope=scope,
        )
        write_audit(
            username,
            "publish.lock_busy",
            {
                "lock_key": busy.lock_key,
                "winner": busy.winner,
                "screen_id": screen_id,
                "window_id": window_id,
                "scope": scope,
                "case": "signboard-03/关闭窗侧屏案",
            },
        )
    except Exception:  # noqa: BLE001
        pass
    raise busy


@router.post("/official")
def publish_official(body: dict, authorization: str | None = Header(default=None)):
    """甲路径：同事务写入正式发布并升版本；关闭窗整笔拒写。"""
    user = current_user(authorization)
    require_writer(user)
    screen_id = require_positive_int(body.get("screen_id"), "屏幕编号")
    playlist_id = require_positive_int(body.get("playlist_id"), "清单编号")
    window_id = require_positive_int(body.get("window_id"), "时段编号")
    summary = require_title(body.get("summary") or "正式发布", "发布摘要")
    layout_id = body.get("layout_id")

    username = user["username"]
    owner = new_owner(username)
    keys = _publish_keys(screen_id, window_id)
    _wait_pre_lock_barrier()
    try:
        acquire_many(keys, owner)
    except LockBusy as busy:
        _handle_lock_busy(
            busy,
            username=username,
            screen_id=screen_id,
            window_id=window_id,
            summary=summary,
            scope="official",
        )

    _post_lock_hold()
    version = None
    pid = None
    try:
        with immediate_tx() as conn:
            # 同事务跨表联查时段状态（账实），关闭则整笔回滚，绝无 INSERT
            _, _, window = _load_refs(conn, screen_id, playlist_id, window_id)
            prev = conn.execute(
                "SELECT version FROM publications WHERE screen_id=? AND official=1",
                (screen_id,),
            ).fetchone()
            version = (prev["version"] + 1) if prev else 1
            conn.execute(
                "DELETE FROM publications WHERE screen_id=? AND official=1",
                (screen_id,),
            )
            cur = conn.execute(
                """
                INSERT INTO publications(screen_id,playlist_id,window_id,layout_id,version,
                                          summary,status,official,published_at,published_by)
                VALUES(?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    screen_id,
                    playlist_id,
                    window_id,
                    layout_id,
                    version,
                    summary,
                    "published",
                    1,
                    time.time(),
                    username,
                ),
            )
            pid = cur.lastrowid
        # 事务已提交，再写同源历史/审计
        write_history("publication", pid, "publish_official", summary, username)
        write_audit(username, "publish.official", {"id": pid, "version": version})
        return {"id": pid, "version": version, "path": "official"}
    except WindowClosedError as exc:
        record_window_denied(
            window_id=window_id,
            actor=username,
            summary=summary,
            via="正式发布（甲）",
            status=exc.window_status,
        )
        raise
    finally:
        for key in reversed(keys):
            release(key, owner)


@router.post("/shadow")
def create_shadow(body: dict, authorization: str | None = Header(default=None)):
    """乙路径第一步：只写影子草案，正式区零改。

    关闭窗也允许落影子（“关闭窗只许影子发布草案”），但屏幕/清单等其它闸仍校验。
    """
    user = current_user(authorization)
    require_writer(user)
    screen_id = require_positive_int(body.get("screen_id"), "屏幕编号")
    playlist_id = require_positive_int(body.get("playlist_id"), "清单编号")
    window_id = require_positive_int(body.get("window_id"), "时段编号")
    summary = require_title(body.get("summary") or "影子发布草案", "发布摘要")
    layout_id = body.get("layout_id")

    with connect() as conn:
        _load_refs(conn, screen_id, playlist_id, window_id, require_window_open=False)
        cur = conn.execute(
            """
            INSERT INTO publish_shadows(screen_id,playlist_id,window_id,layout_id,summary,
                                        status,created_at,created_by)
            VALUES(?,?,?,?,?,'open',?,?)
            """,
            (
                screen_id,
                playlist_id,
                window_id,
                layout_id,
                summary,
                time.time(),
                user["username"],
            ),
        )
        sid = cur.lastrowid
        conn.commit()
    write_history("publish_shadow", sid, "create", summary, user["username"])
    return {"id": sid, "path": "shadow", "status": "open"}


@router.post("/shadow/{shadow_id}/promote")
def promote_shadow(shadow_id: int, authorization: str | None = Header(default=None)):
    """乙路径升正：窗仍关闭则拒升；窗重开后原子落正式区（正式区升正前零改）。"""
    user = current_user(authorization)
    require_writer(user)
    username = user["username"]

    with connect() as conn:
        sh = conn.execute("SELECT * FROM publish_shadows WHERE id=?", (shadow_id,)).fetchone()
        if not sh:
            raise HTTPException(404, "影子不存在")
        if sh["status"] != "open":
            raise HTTPException(409, "影子不可升正")
        screen_id = sh["screen_id"]
        window_id = sh["window_id"]

    owner = new_owner(username)
    keys = _publish_keys(screen_id, window_id)
    _wait_pre_lock_barrier()
    try:
        acquire_many(keys, owner)
    except LockBusy as busy:
        _handle_lock_busy(
            busy,
            username=username,
            screen_id=screen_id,
            window_id=window_id,
            summary=f"升正影子 {shadow_id}",
            scope="promote",
        )

    _post_lock_hold()
    version = None
    pid = None
    try:
        with immediate_tx() as conn:
            sh = conn.execute(
                "SELECT * FROM publish_shadows WHERE id=?", (shadow_id,)
            ).fetchone()
            if not sh:
                raise HTTPException(404, "影子不存在")
            if sh["status"] != "open":
                raise HTTPException(409, "影子不可升正")
            # 升正前在同一立即写事务内联查时段状态；关闭 → WindowClosedError 整笔回滚
            _load_refs(
                conn,
                sh["screen_id"],
                sh["playlist_id"],
                sh["window_id"],
                require_window_open=True,
            )
            prev = conn.execute(
                "SELECT version FROM publications WHERE screen_id=? AND official=1",
                (sh["screen_id"],),
            ).fetchone()
            version = (prev["version"] + 1) if prev else 1
            conn.execute(
                "DELETE FROM publications WHERE screen_id=? AND official=1",
                (sh["screen_id"],),
            )
            cur = conn.execute(
                """
                INSERT INTO publications(screen_id,playlist_id,window_id,layout_id,version,
                                          summary,status,official,published_at,published_by)
                VALUES(?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    sh["screen_id"],
                    sh["playlist_id"],
                    sh["window_id"],
                    sh["layout_id"],
                    version,
                    sh["summary"],
                    "published",
                    1,
                    time.time(),
                    username,
                ),
            )
            pid = cur.lastrowid
            conn.execute(
                "UPDATE publish_shadows SET status='promoted' WHERE id=?",
                (shadow_id,),
            )
        write_history(
            "publication", pid, "promote_shadow", f"升正影子 {shadow_id}", username
        )
        write_audit(
            username, "publish.promote", {"shadow_id": shadow_id, "id": pid}
        )
        return {"id": pid, "version": version, "path": "shadow_promote"}
    except WindowClosedError as exc:
        record_window_denied(
            window_id=window_id,
            actor=username,
            summary=f"升正影子 {shadow_id}",
            via="影子升正（乙）",
            status=exc.window_status,
        )
        raise
    finally:
        for key in reversed(keys):
            release(key, owner)
