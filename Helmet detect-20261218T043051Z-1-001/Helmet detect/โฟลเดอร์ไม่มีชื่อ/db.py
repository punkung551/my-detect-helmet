"""SQLite persistence layer for Smart Traffic AI."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
MODEL_DATA_DIR = DATA_DIR / "model"
DB_PATH = DATA_DIR / "traffic.db"

for _d in (DATA_DIR, MODEL_DATA_DIR):
    _d.mkdir(parents=True, exist_ok=True)

DEFAULT_SETTINGS: dict[str, Any] = {
    "conf_threshold": 0.45,
    "imgsz": 640,
    "frame_skip": 1,
    "dual_model": True,
    "cooldown_sec": 10.0,
    "evidence_dir": str(BASE_DIR / "logs" / "snapshots"),
    "retention_days": 30,
    "session_timeout_min": 60,
    "web_notify_popup": True,
    "web_notify_sound": False,
    "web_notify_duration_sec": 4,
    "line_enabled": False,
    "line_token": "",
    "telegram_enabled": False,
    "telegram_bot_token": "",
    "telegram_chat_id": "",
    "cameras": [
        {"id": "cam-1", "name": "กล้องจุดที่ 1 (หลัก)", "location": "หน้าประตูทางเข้า", "source": "0", "enabled": False},
        {"id": "cam-2", "name": "กล้องจุดที่ 2", "location": "สี่แยกไฟแดง", "source": "", "enabled": False},
        {"id": "cam-3", "name": "กล้องจุดที่ 3", "location": "ถนนสายหลักฝั่งเหนือ", "source": "", "enabled": False},
        {"id": "cam-4", "name": "กล้องจุดที่ 4", "location": "จุดกลับรถ", "source": "", "enabled": False},
    ],
}

_db_lock = threading.Lock()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    if salt is None:
        salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
    return digest, salt


def verify_password(password: str, stored_hash: str, salt: str) -> bool:
    cand, _ = hash_password(password, salt)
    return hmac.compare_digest(cand, stored_hash)


def init_db() -> None:
    with _db_lock, _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                username TEXT PRIMARY KEY,
                role TEXT NOT NULL,
                display_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                salt TEXT NOT NULL,
                failed_attempts INTEGER NOT NULL DEFAULT 0,
                locked_until REAL NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS detections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at REAL NOT NULL,
                date_str TEXT NOT NULL,
                time_str TEXT NOT NULL,
                hour_str TEXT NOT NULL,
                camera_id TEXT NOT NULL,
                camera_name TEXT NOT NULL,
                camera_location TEXT NOT NULL,
                cls TEXT NOT NULL,
                label TEXT NOT NULL,
                confidence REAL NOT NULL,
                bike_count INTEGER NOT NULL DEFAULT 0,
                snapshot_file TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT ''
            );

            CREATE INDEX IF NOT EXISTS idx_det_date ON detections(date_str);
            CREATE INDEX IF NOT EXISTS idx_det_cam ON detections(camera_id);
            CREATE INDEX IF NOT EXISTS idx_det_cls ON detections(cls);

            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                username TEXT NOT NULL,
                action TEXT NOT NULL,
                target TEXT NOT NULL DEFAULT '',
                detail TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'info',
                ip TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL
            );
            """
        )

        # Seed default 2 accounts if missing
        now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        defaults = [
            ("admin", "admin", "ผู้ดูแลระบบ (Admin)", "admin1234"),
            ("viewer", "viewer", "เจ้าหน้าที่ดูข้อมูล (User)", "viewer1234"),
        ]
        for uname, role, dname, raw_pw in defaults:
            row = conn.execute("SELECT username FROM users WHERE username = ?", (uname,)).fetchone()
            if not row:
                pw_hash, salt = hash_password(raw_pw)
                conn.execute(
                    """
                    INSERT INTO users(username, role, display_name, password_hash, salt, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (uname, role, dname, pw_hash, salt, now_iso),
                )

        # Seed default settings if empty
        existing_cfg = conn.execute("SELECT COUNT(*) AS c FROM settings").fetchone()["c"]
        if existing_cfg == 0:
            for k, v in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT INTO settings(key, value_json) VALUES (?, ?)",
                    (k, json.dumps(v, ensure_ascii=False)),
                )
        conn.commit()


# ---------------- SETTINGS ----------------

def get_settings() -> dict[str, Any]:
    cfg = json.loads(json.dumps(DEFAULT_SETTINGS))
    with _db_lock, _connect() as conn:
        for row in conn.execute("SELECT key, value_json FROM settings"):
            try:
                cfg[row["key"]] = json.loads(row["value_json"])
            except json.JSONDecodeError:
                pass
    return cfg


def save_settings(new_cfg: dict[str, Any]) -> dict[str, Any]:
    with _db_lock, _connect() as conn:
        for k, v in new_cfg.items():
            conn.execute(
                "INSERT OR REPLACE INTO settings(key, value_json) VALUES (?, ?)",
                (k, json.dumps(v, ensure_ascii=False)),
            )
        conn.commit()
    return get_settings()


def reset_settings() -> dict[str, Any]:
    return save_settings(json.loads(json.dumps(DEFAULT_SETTINGS)))


# ---------------- USERS & AUTH ----------------

def get_user(username: str) -> dict[str, Any] | None:
    with _db_lock, _connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        return dict(row) if row else None


def list_users() -> list[dict[str, Any]]:
    now = time.time()
    with _db_lock, _connect() as conn:
        rows = conn.execute(
            "SELECT username, role, display_name, failed_attempts, locked_until, updated_at FROM users ORDER BY role, username"
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        rem = max(0, int(round(d["locked_until"] - now)))
        d["is_locked"] = rem > 0
        d["lock_remaining_sec"] = rem
        out.append(d)
    return out


def record_login_attempt(username: str, success: bool, max_attempts: int = 5, lock_seconds: int = 60) -> tuple[bool, int]:
    now = time.time()
    with _db_lock, _connect() as conn:
        row = conn.execute("SELECT failed_attempts, locked_until FROM users WHERE username = ?", (username,)).fetchone()
        if not row:
            return False, 0
        if success:
            conn.execute(
                "UPDATE users SET failed_attempts = 0, locked_until = 0 WHERE username = ?",
                (username,),
            )
            conn.commit()
            return False, 0
        attempts = int(row["failed_attempts"]) + 1
        locked_until = float(row["locked_until"])
        if attempts >= max_attempts:
            locked_until = now + lock_seconds
            attempts = 0
        conn.execute(
            "UPDATE users SET failed_attempts = ?, locked_until = ? WHERE username = ?",
            (attempts, locked_until, username),
        )
        conn.commit()
        rem = max(0, int(round(locked_until - now)))
        return rem > 0, rem


def unlock_user(username: str) -> bool:
    with _db_lock, _connect() as conn:
        cur = conn.execute(
            "UPDATE users SET failed_attempts = 0, locked_until = 0 WHERE username = ?",
            (username,),
        )
        conn.commit()
        return cur.rowcount > 0


def change_user_password(username: str, new_password: str) -> bool:
    pw_hash, salt = hash_password(new_password)
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _db_lock, _connect() as conn:
        cur = conn.execute(
            "UPDATE users SET password_hash = ?, salt = ?, updated_at = ? WHERE username = ?",
            (pw_hash, salt, now_iso, username),
        )
        conn.commit()
        return cur.rowcount > 0


# ---------------- AUDIT LOGS ----------------

def add_audit_log(username: str, action: str, target: str = "", detail: str = "", status: str = "info", ip: str = "") -> None:
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _db_lock, _connect() as conn:
        conn.execute(
            """
            INSERT INTO audit_logs(created_at, username, action, target, detail, status, ip)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (now_iso, username, action, target, detail, status, ip),
        )
        conn.commit()


def query_audit_logs(search: str = "", status: str = "", limit: int = 200) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if status:
        clauses.append("status = ?")
        params.append(status)
    if search:
        clauses.append("(username LIKE ? OR action LIKE ? OR target LIKE ? OR detail LIKE ?)")
        like = f"%{search}%"
        params.extend([like, like, like, like])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with _db_lock, _connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM audit_logs {where} ORDER BY id DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def clear_audit_logs() -> int:
    with _db_lock, _connect() as conn:
        cur = conn.execute("DELETE FROM audit_logs")
        conn.commit()
        return cur.rowcount


# ---------------- DETECTIONS & DASHBOARD ----------------

def insert_detection(
    camera_id: str,
    camera_name: str,
    camera_location: str,
    cls: str,
    label: str,
    confidence: float,
    bike_count: int = 0,
    snapshot_file: str = "",
    source: str = "",
) -> int:
    now = time.time()
    dt = datetime.fromtimestamp(now)
    with _db_lock, _connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO detections(
                created_at, date_str, time_str, hour_str,
                camera_id, camera_name, camera_location,
                cls, label, confidence, bike_count, snapshot_file, source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now,
                dt.strftime("%Y-%m-%d"),
                dt.strftime("%H:%M:%S"),
                dt.strftime("%H:00"),
                camera_id,
                camera_name,
                camera_location,
                cls,
                label,
                round(confidence, 1),
                int(bike_count),
                snapshot_file,
                source,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)


def _build_detection_where(
    start_dt: str = "",
    end_dt: str = "",
    camera_id: str = "",
    cls: str = "",
    min_conf: float = 0.0,
    search: str = "",
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if start_dt:
        # Accept YYYY-MM-DD or YYYY-MM-DDTHH:MM
        s_norm = start_dt.replace("T", " ")
        clauses.append("(date_str || ' ' || time_str) >= ?")
        params.append(s_norm if len(s_norm) > 10 else f"{s_norm} 00:00:00")
    if end_dt:
        e_norm = end_dt.replace("T", " ")
        clauses.append("(date_str || ' ' || time_str) <= ?")
        params.append(f"{e_norm}:59" if len(e_norm) == 16 else (e_norm if len(e_norm) > 10 else f"{e_norm} 23:59:59"))
    if camera_id:
        clauses.append("camera_id = ?")
        params.append(camera_id)
    if cls:
        clauses.append("cls = ?")
        params.append(cls)
    if min_conf > 0:
        clauses.append("confidence >= ?")
        params.append(min_conf)
    if search:
        like = f"%{search}%"
        clauses.append("(camera_name LIKE ? OR camera_location LIKE ? OR label LIKE ? OR source LIKE ?)")
        params.extend([like, like, like, like])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where, params


def query_detections(
    page: int = 1,
    page_size: int = 12,
    start_dt: str = "",
    end_dt: str = "",
    camera_id: str = "",
    cls: str = "",
    min_conf: float = 0.0,
    search: str = "",
) -> dict[str, Any]:
    page = max(1, page)
    page_size = max(1, min(100, page_size))
    where, params = _build_detection_where(start_dt, end_dt, camera_id, cls, min_conf, search)
    offset = (page - 1) * page_size
    with _db_lock, _connect() as conn:
        total = int(conn.execute(f"SELECT COUNT(*) AS c FROM detections {where}", params).fetchone()["c"])
        rows = conn.execute(
            f"SELECT * FROM detections {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, page_size, offset),
        ).fetchall()
    items = []
    for r in rows:
        d = dict(r)
        d["snapshot_url"] = f"/api/snapshots/{d['snapshot_file']}" if d["snapshot_file"] else ""
        items.append(d)
    total_pages = max(1, (total + page_size - 1) // page_size)
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


def delete_detection(det_id: int, evidence_dir: str) -> dict[str, Any] | None:
    with _db_lock, _connect() as conn:
        row = conn.execute("SELECT * FROM detections WHERE id = ?", (det_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        conn.execute("DELETE FROM detections WHERE id = ?", (det_id,))
        conn.commit()
    if d.get("snapshot_file"):
        p = Path(evidence_dir) / d["snapshot_file"]
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass
    return d


def get_dashboard_stats() -> dict[str, Any]:
    today = datetime.now().strftime("%Y-%m-%d")
    seven_days_ago = (datetime.now() - timedelta(days=6)).strftime("%Y-%m-%d")
    with _db_lock, _connect() as conn:
        # Today summary
        today_row = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN cls = 'no_helmet' THEN 1 ELSE 0 END) AS no_helmet,
                SUM(CASE WHEN cls = 'helmet' THEN 1 ELSE 0 END) AS helmet,
                COALESCE(SUM(bike_count), 0) AS bikes
            FROM detections
            WHERE date_str = ?
            """,
            (today,),
        ).fetchone()

        t_total = int(today_row["total"] or 0)
        t_no = int(today_row["no_helmet"] or 0)
        t_ok = int(today_row["helmet"] or 0)
        t_bikes = int(today_row["bikes"] or 0)
        no_helmet_pct = round((t_no / (t_no + t_ok)) * 100, 1) if (t_no + t_ok) > 0 else 0.0

        # Hourly today
        hourly_rows = conn.execute(
            """
            SELECT hour_str AS label,
                SUM(CASE WHEN cls = 'no_helmet' THEN 1 ELSE 0 END) AS no_helmet,
                SUM(CASE WHEN cls = 'helmet' THEN 1 ELSE 0 END) AS helmet
            FROM detections
            WHERE date_str = ?
            GROUP BY hour_str
            ORDER BY hour_str
            """,
            (today,),
        ).fetchall()

        # Daily last 7 days
        daily_rows = conn.execute(
            """
            SELECT date_str AS label,
                SUM(CASE WHEN cls = 'no_helmet' THEN 1 ELSE 0 END) AS no_helmet,
                SUM(CASE WHEN cls = 'helmet' THEN 1 ELSE 0 END) AS helmet
            FROM detections
            WHERE date_str >= ?
            GROUP BY date_str
            ORDER BY date_str
            """,
            (seven_days_ago,),
        ).fetchall()

        # Per camera
        cam_rows = conn.execute(
            """
            SELECT camera_name AS label,
                SUM(CASE WHEN cls = 'no_helmet' THEN 1 ELSE 0 END) AS no_helmet,
                SUM(CASE WHEN cls = 'helmet' THEN 1 ELSE 0 END) AS helmet
            FROM detections
            GROUP BY camera_id, camera_name
            ORDER BY (no_helmet + helmet) DESC
            LIMIT 8
            """
        ).fetchall()

        recent_rows = conn.execute(
            "SELECT * FROM detections ORDER BY id DESC LIMIT 8"
        ).fetchall()

    recent = []
    for r in recent_rows:
        d = dict(r)
        d["snapshot_url"] = f"/api/snapshots/{d['snapshot_file']}" if d["snapshot_file"] else ""
        recent.append(d)

    return {
        "summary": {
            "today_total": t_total,
            "no_helmet": t_no,
            "helmet": t_ok,
            "bikes": t_bikes,
            "no_helmet_pct": no_helmet_pct,
        },
        "hourly": [dict(r) for r in hourly_rows],
        "daily": [dict(r) for r in daily_rows],
        "by_camera": [dict(r) for r in cam_rows],
        "recent": recent,
    }


def get_report_data(start_dt: str = "", end_dt: str = "", camera_id: str = "", cls: str = "") -> dict[str, Any]:
    where, params = _build_detection_where(start_dt, end_dt, camera_id, cls, 0.0, "")
    with _db_lock, _connect() as conn:
        agg = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN cls = 'no_helmet' THEN 1 ELSE 0 END) AS no_helmet,
                SUM(CASE WHEN cls = 'helmet' THEN 1 ELSE 0 END) AS helmet,
                COALESCE(SUM(bike_count), 0) AS bikes,
                COALESCE(AVG(confidence), 0) AS avg_conf
            FROM detections {where}
            """,
            params,
        ).fetchone()
        rows = conn.execute(
            f"SELECT * FROM detections {where} ORDER BY id DESC LIMIT 500",
            params,
        ).fetchall()
    t_no = int(agg["no_helmet"] or 0)
    t_ok = int(agg["helmet"] or 0)
    return {
        "summary": {
            "total": int(agg["total"] or 0),
            "no_helmet": t_no,
            "helmet": t_ok,
            "bikes": int(agg["bikes"] or 0),
            "no_helmet_pct": round((t_no / (t_no + t_ok)) * 100, 1) if (t_no + t_ok) > 0 else 0.0,
            "avg_conf": round(float(agg["avg_conf"] or 0), 1),
        },
        "rows": [dict(r) for r in rows],
    }


def cleanup_old_evidence(retention_days: int, evidence_dir: str) -> int:
    cutoff = time.time() - (max(1, retention_days) * 86400)
    removed = 0
    with _db_lock, _connect() as conn:
        old_rows = conn.execute(
            "SELECT id, snapshot_file FROM detections WHERE created_at < ?",
            (cutoff,),
        ).fetchall()
        for r in old_rows:
            if r["snapshot_file"]:
                p = Path(evidence_dir) / r["snapshot_file"]
                if p.exists():
                    try:
                        p.unlink()
                    except OSError:
                        pass
            removed += 1
        conn.execute("DELETE FROM detections WHERE created_at < ?", (cutoff,))
        conn.commit()
    return removed


def get_db_size_bytes() -> int:
    return DB_PATH.stat().st_size if DB_PATH.exists() else 0
