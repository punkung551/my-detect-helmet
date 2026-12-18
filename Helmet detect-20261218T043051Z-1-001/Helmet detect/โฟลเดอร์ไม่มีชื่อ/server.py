"""Smart Traffic AI — Local Management & Helmet Detection Web Server."""

from __future__ import annotations

import base64
import csv
import importlib.util
import io
import logging
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from collections import deque
from functools import wraps
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

_REQUIRED = ("flask", "cv2", "ultralytics", "psutil")
if any(importlib.util.find_spec(m) is None for m in _REQUIRED):
    _fallback_py = Path.home() / "AppData" / "Local" / "Python" / "pythoncore-3.14-64" / "python.exe"
    if _fallback_py.exists() and Path(sys.executable).resolve() != _fallback_py.resolve():
        raise SystemExit(subprocess.call([str(_fallback_py), __file__, *sys.argv[1:]]))
    print("[Error] ไม่พบไลบรารีที่จำเป็น กรุณารัน: py -m pip install -r requirements.txt")
    raise SystemExit(1)

import cv2
import numpy as np
import psutil
import torch
from flask import Flask, Response, jsonify, request, send_from_directory, session

import db
import model_metrics
from camera_manager import DetectionEngine, list_available_models

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
LOGS_DIR = BASE_DIR / "logs"
UPLOAD_DIR = LOGS_DIR / "uploads"
SYSTEM_LOG_PATH = LOGS_DIR / "system.log"
SECRET_KEY_PATH = db.DATA_DIR / ".secret_key"

for _d in (LOGS_DIR, UPLOAD_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# Logging setup with recent error ring buffer
recent_errors_buf: deque[dict[str, str]] = deque(maxlen=50)


class _ErrorBufferHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno >= logging.WARNING:
            recent_errors_buf.appendleft({
                "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(record.created)),
                "level": record.levelname,
                "message": self.format(record),
            })


logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
_file_handler = RotatingFileHandler(str(SYSTEM_LOG_PATH), maxBytes=2_000_000, backupCount=3, encoding="utf-8")
_file_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
_err_handler = _ErrorBufferHandler()
_err_handler.setFormatter(logging.Formatter("%(message)s"))
logging.getLogger().addHandler(_file_handler)
logging.getLogger().addHandler(_err_handler)
logger = logging.getLogger("smart_traffic")

app = Flask(__name__, static_folder=str(WEB_DIR), static_url_path="")
if SECRET_KEY_PATH.exists():
    app.secret_key = SECRET_KEY_PATH.read_text(encoding="utf-8").strip()
else:
    _sk = secrets.token_hex(32)
    SECRET_KEY_PATH.write_text(_sk, encoding="utf-8")
    app.secret_key = _sk

SERVER_START_TIME = time.time()

db.init_db()
model_metrics.ensure_default_meta()
engine = DetectionEngine()
if "--no-cameras" not in sys.argv:
    engine.start_configured_cameras()


# ---------------- AUTH HELPERS ----------------

def _client_ip() -> str:
    return request.remote_addr or "127.0.0.1"


def _current_user() -> dict[str, Any] | None:
    uname = session.get("username")
    if not uname:
        return None
    last_active = float(session.get("last_active", 0))
    timeout_sec = max(1, int(engine.settings.get("session_timeout_min", 60))) * 60
    if (time.time() - last_active) > timeout_sec:
        session.clear()
        return None
    session["last_active"] = time.time()
    user = db.get_user(uname)
    if not user:
        session.clear()
        return None
    return {
        "username": user["username"],
        "role": user["role"],
        "display_name": user["display_name"],
    }


def login_required(fn):
    @wraps(fn)
    def _wrap(*args, **kwargs):
        user = _current_user()
        if not user:
            return jsonify({"ok": False, "error": "กรุณาเข้าสู่ระบบ", "code": "UNAUTHORIZED"}), 401
        return fn(*args, **kwargs)
    return _wrap


def admin_required(fn):
    @wraps(fn)
    def _wrap(*args, **kwargs):
        user = _current_user()
        if not user:
            return jsonify({"ok": False, "error": "กรุณาเข้าสู่ระบบ", "code": "UNAUTHORIZED"}), 401
        if user["role"] != "admin":
            return jsonify({"ok": False, "error": "สิทธิ์ไม่เพียงพอ (เฉพาะ Admin)", "code": "FORBIDDEN"}), 403
        return fn(*args, **kwargs)
    return _wrap


@app.route("/")
def index():
    return send_from_directory(WEB_DIR, "index.html")


# ---------------- 1. AUTH ----------------

@app.route("/api/auth/login", methods=["POST"])
def api_login():
    data = request.get_json(silent=True) or {}
    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))
    ip = _client_ip()

    user = db.get_user(username)
    now = time.time()
    if user and float(user["locked_until"]) > now:
        rem = max(1, int(round(float(user["locked_until"]) - now)))
        db.add_audit_log(username or "-", "LOGIN_BLOCKED", username, f"บัญชีถูกล็อกอีก {rem} วินาที", "failed", ip)
        return jsonify({
            "ok": False,
            "locked": True,
            "lock_remaining_sec": rem,
            "error": f"บัญชีถูกล็อกชั่วคราว กรุณารอ {rem} วินาที",
        }), 423

    if not user or not db.verify_password(password, user["password_hash"], user["salt"]):
        locked, rem = db.record_login_attempt(username, success=False, max_attempts=5, lock_seconds=60)
        db.add_audit_log(username or "-", "LOGIN_FAILED", username, "ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง", "failed", ip)
        if locked:
            return jsonify({
                "ok": False,
                "locked": True,
                "lock_remaining_sec": rem,
                "error": f"กรอกรหัสผิดเกินกำหนด บัญชีถูกล็อก {rem} วินาที",
            }), 423
        return jsonify({"ok": False, "locked": False, "error": "ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง"}), 401

    db.record_login_attempt(username, success=True)
    session["username"] = user["username"]
    session["last_active"] = time.time()
    db.add_audit_log(user["username"], "LOGIN_SUCCESS", user["username"], f"เข้าสู่ระบบ ({user['role']})", "success", ip)
    return jsonify({
        "ok": True,
        "user": {
            "username": user["username"],
            "role": user["role"],
            "display_name": user["display_name"],
        },
    })


@app.route("/api/auth/logout", methods=["POST"])
def api_logout():
    user = _current_user()
    if user:
        db.add_audit_log(user["username"], "LOGOUT", user["username"], "ออกจากระบบ", "info", _client_ip())
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/auth/me")
def api_me():
    user = _current_user()
    if not user:
        return jsonify({"ok": False, "authenticated": False}), 200
    return jsonify({
        "ok": True,
        "authenticated": True,
        "user": user,
        "web_notify": {
            "popup": bool(engine.settings.get("web_notify_popup", True)),
            "sound": bool(engine.settings.get("web_notify_sound", False)),
            "duration_sec": int(engine.settings.get("web_notify_duration_sec", 4)),
        },
    })


# ---------------- 2. DASHBOARD ----------------

@app.route("/api/dashboard")
@login_required
def api_dashboard():
    dash = db.get_dashboard_stats()
    cams = [w.status_dict() for w in engine.cameras.values()]
    return jsonify({
        "ok": True,
        **dash,
        "cameras": cams,
        "latest_alert": engine.latest_alert_event,
    })


# ---------------- 3. LIVE CAMERAS & UPLOAD ANALYSIS ----------------

@app.route("/api/cameras")
@login_required
def api_cameras():
    return jsonify({
        "ok": True,
        "cameras": [w.status_dict() for w in engine.cameras.values()],
        "video_state": {
            "running": engine.video_running,
            "label": engine.video_label,
            "fps": engine.video_fps,
            "inference_ms": engine.video_ms,
            "frame_current": engine.video_frame_current,
            "frame_total": engine.video_frame_total,
        },
    })


@app.route("/api/cameras/<cam_id>/reconnect", methods=["POST"])
@admin_required
def api_camera_reconnect(cam_id: str):
    worker = engine.cameras.get(cam_id)
    if not worker:
        return jsonify({"ok": False, "error": "ไม่พบกล้องที่ระบุ"}), 404
    worker.reconnect()
    user = _current_user()
    db.add_audit_log(user["username"], "CAMERA_RECONNECT", cam_id, f"สั่งเชื่อมต่อกล้อง {worker.name} ใหม่", "info", _client_ip())
    return jsonify({"ok": True})


@app.route("/video_feed/<cam_id>")
@login_required
def video_feed_cam(cam_id: str):
    worker = engine.cameras.get(cam_id)
    if not worker:
        return Response(status=404)

    def _gen():
        last_sent = None
        while True:
            with worker.frame_cond:
                while worker.enabled and worker.latest_jpg is last_sent:
                    worker.frame_cond.wait(timeout=0.6)
                    if not worker.enabled:
                        break
                frame_bytes = worker.latest_jpg
                last_sent = frame_bytes
            if not worker.enabled:
                break
            if frame_bytes is None:
                continue
            yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame_bytes + b"\r\n"

    return Response(_gen(), mimetype="multipart/x-mixed-replace; boundary=frame")


@app.route("/video_feed")
@login_required
def video_feed_uploaded():
    def _gen():
        last_sent = None
        while True:
            with engine.video_cond:
                while engine.video_running and engine.video_latest_jpg is last_sent:
                    engine.video_cond.wait(timeout=0.5)
                if not engine.video_running and engine.video_latest_jpg is last_sent:
                    break
                frame_bytes = engine.video_latest_jpg
                last_sent = frame_bytes
            if frame_bytes is None:
                continue
            yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame_bytes + b"\r\n"

    return Response(_gen(), mimetype="multipart/x-mixed-replace; boundary=frame")


@app.route("/api/upload_video", methods=["POST"])
@login_required
def api_upload_video():
    file = request.files.get("file")
    if not file or not file.filename:
        return jsonify({"ok": False, "error": "ไม่พบไฟล์วิดีโอ"}), 400
    ext = Path(file.filename).suffix.lower() or ".mp4"
    save_path = UPLOAD_DIR / f"{uuid.uuid4().hex}{ext}"
    file.save(str(save_path))
    ok, msg = engine.start_video(save_path, file.filename)
    if not ok:
        return jsonify({"ok": False, "error": msg}), 400
    return jsonify({"ok": True, "filename": file.filename})


@app.route("/api/video/stop", methods=["POST"])
@login_required
def api_video_stop():
    engine.stop_video()
    return jsonify({"ok": True})


@app.route("/api/detect_image", methods=["POST"])
@login_required
def api_detect_image():
    file = request.files.get("file")
    if not file:
        return jsonify({"ok": False, "error": "ไม่พบไฟล์ภาพ"}), 400
    raw_bytes = np.frombuffer(file.read(), np.uint8)
    frame = cv2.imdecode(raw_bytes, cv2.IMREAD_COLOR)
    if frame is None:
        return jsonify({"ok": False, "error": "ไฟล์ภาพไม่ถูกต้องหรืออ่านไม่ได้"}), 400

    annotated, detections, counts, elapsed_ms = engine.infer_frame(
        frame,
        camera_id="image-upload",
        camera_name="อัปโหลดภาพ",
        camera_location=file.filename or "upload.jpg",
        source_name=f"ภาพ: {file.filename or 'upload.jpg'}",
        force_record=True,
    )
    h, w = annotated.shape[:2]
    if w > 1400:
        annotated = cv2.resize(annotated, (1400, int(h * 1400 / w)))
    ok_jpg, buf = cv2.imencode(".jpg", annotated, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok_jpg:
        return jsonify({"ok": False, "error": "เข้ารหัสภาพผลลัพธ์ไม่สำเร็จ"}), 500
    b64 = "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")
    return jsonify({
        "ok": True,
        "image": b64,
        "detections": detections,
        "counts": counts,
        "inference_ms": elapsed_ms,
        "filename": file.filename,
    })


@app.route("/api/detect_frame", methods=["POST"])
@login_required
def api_detect_frame():
    """Lightweight frame inference for Browser Camera (returns bbox JSON only)."""
    file = request.files.get("file")
    if not file:
        return jsonify({"ok": False, "error": "ไม่พบเฟรมภาพ"}), 400
    raw_bytes = np.frombuffer(file.read(), np.uint8)
    frame = cv2.imdecode(raw_bytes, cv2.IMREAD_COLOR)
    if frame is None:
        return jsonify({"ok": False, "error": "ไม่สามารถอ่านเฟรมภาพได้"}), 400

    user = _current_user()
    uname = user["username"] if user else "guest"
    cam_label = str(request.form.get("camera_label", "")).strip() or f"กล้องผู้ชม ({uname})"
    h, w = frame.shape[:2]

    _, detections, counts, elapsed_ms = engine.infer_frame(
        frame,
        camera_id=f"browser-{uname}",
        camera_name=cam_label,
        camera_location="Browser Camera",
        source_name=f"กล้องเบราว์เซอร์ ({uname})",
        force_record=False,
    )
    return jsonify({
        "ok": True,
        "detections": detections,
        "counts": counts,
        "inference_ms": elapsed_ms,
        "frame_w": w,
        "frame_h": h,
    })


# ---------------- 4. DETECTION HISTORY ----------------

@app.route("/api/snapshots/<path:filename>")
@login_required
def api_snapshot_file(filename: str):
    ev_dir = Path(str(engine.settings.get("evidence_dir", LOGS_DIR / "snapshots")))
    return send_from_directory(ev_dir, filename)


@app.route("/api/detections")
@login_required
def api_detections():
    page = int(request.args.get("page", 1))
    page_size = int(request.args.get("page_size", 12))
    start_dt = request.args.get("start_dt", "").strip()
    end_dt = request.args.get("end_dt", "").strip()
    camera_id = request.args.get("camera_id", "").strip()
    cls = request.args.get("cls", "").strip()
    min_conf = float(request.args.get("min_conf", 0) or 0)
    search = request.args.get("search", "").strip()
    res = db.query_detections(page, page_size, start_dt, end_dt, camera_id, cls, min_conf, search)
    return jsonify({"ok": True, **res})


@app.route("/api/detections/<int:det_id>", methods=["DELETE"])
@admin_required
def api_delete_detection(det_id: int):
    ev_dir = str(engine.settings.get("evidence_dir", LOGS_DIR / "snapshots"))
    deleted = db.delete_detection(det_id, ev_dir)
    if not deleted:
        return jsonify({"ok": False, "error": "ไม่พบรายการที่ต้องการลบ"}), 404
    user = _current_user()
    db.add_audit_log(
        user["username"],
        "DELETE_DETECTION",
        f"det#{det_id}",
        f"ลบรายการ {deleted['cls']} ({deleted['camera_name']} @ {deleted['date_str']} {deleted['time_str']})",
        "info",
        _client_ip(),
    )
    return jsonify({"ok": True})


# ---------------- 5. MODEL PERFORMANCE ----------------

@app.route("/api/models")
@login_required
def api_models():
    return jsonify({
        "ok": True,
        "active": engine.active_model_path.name,
        "models": list_available_models(),
        "classes": {str(k): v for k, v in engine.helmet_model.names.items()},
    })


@app.route("/api/models/select", methods=["POST"])
@admin_required
def api_models_select():
    data = request.get_json(silent=True) or {}
    filename = str(data.get("filename", "")).strip()
    ok, msg = engine.switch_model(filename)
    if not ok:
        return jsonify({"ok": False, "error": msg}), 400
    user = _current_user()
    db.add_audit_log(user["username"], "MODEL_SWITCH", filename, f"เปลี่ยนโมเดลเป็น {filename}", "info", _client_ip())
    return jsonify({
        "ok": True,
        "active": engine.active_model_path.name,
        "classes": {str(k): v for k, v in engine.helmet_model.names.items()},
    })


@app.route("/api/model/performance")
@login_required
def api_model_performance():
    size_mb = engine.active_model_path.stat().st_size / (1024 * 1024) if engine.active_model_path.exists() else 0.0
    classes = {str(k): v for k, v in engine.helmet_model.names.items()}
    perf = model_metrics.get_model_performance(engine.active_model_path.name, classes, size_mb)
    return jsonify({"ok": True, **perf})


@app.route("/api/model/upload_results", methods=["POST"])
@admin_required
def api_model_upload_results():
    file = request.files.get("file")
    if not file or not file.filename:
        return jsonify({"ok": False, "error": "กรุณาเลือกไฟล์ results.csv"}), 400
    if not file.filename.lower().endswith(".csv"):
        return jsonify({"ok": False, "error": "รองรับเฉพาะไฟล์ .csv จาก Ultralytics YOLOv8"}), 400
    raw = file.read()
    model_metrics.RESULTS_CSV_PATH.write_bytes(raw)
    parsed = model_metrics.parse_results_csv(model_metrics.RESULTS_CSV_PATH)
    if not parsed["has_csv"]:
        return jsonify({"ok": False, "error": "ไม่พบคอลัมน์ข้อมูล Epoch ในไฟล์ CSV"}), 400
    user = _current_user()
    db.add_audit_log(
        user["username"],
        "UPLOAD_RESULTS_CSV",
        file.filename,
        f"อัปโหลด results.csv ({len(parsed['epochs'])} epochs)",
        "info",
        _client_ip(),
    )
    return jsonify({"ok": True, "epochs_count": len(parsed["epochs"])})


# ---------------- 6. REPORTS (ADMIN) ----------------

@app.route("/api/reports/summary")
@admin_required
def api_reports_summary():
    start_dt = request.args.get("start_dt", "").strip()
    end_dt = request.args.get("end_dt", "").strip()
    camera_id = request.args.get("camera_id", "").strip()
    cls = request.args.get("cls", "").strip()
    rep = db.get_report_data(start_dt, end_dt, camera_id, cls)
    return jsonify({"ok": True, **rep})


@app.route("/api/reports/export")
@admin_required
def api_reports_export():
    start_dt = request.args.get("start_dt", "").strip()
    end_dt = request.args.get("end_dt", "").strip()
    camera_id = request.args.get("camera_id", "").strip()
    cls = request.args.get("cls", "").strip()
    rep = db.get_report_data(start_dt, end_dt, camera_id, cls)

    out = io.StringIO()
    out.write("\ufeff")
    writer = csv.writer(out)
    writer.writerow(["ID", "Date", "Time", "Camera", "Location", "Class", "Label", "Confidence (%)", "Bikes", "Source"])
    for r in rep["rows"]:
        writer.writerow([
            r["id"], r["date_str"], r["time_str"], r["camera_name"],
            r["camera_location"], r["cls"], r["label"], r["confidence"], r["bike_count"], r["source"],
        ])
    user = _current_user()
    db.add_audit_log(user["username"], "EXPORT_REPORT_CSV", "report", f"ส่งออกรายงาน {len(rep['rows'])} แถว", "info", _client_ip())
    return Response(
        out.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=helmet_report.csv"},
    )


# ---------------- 7. SYSTEM STATUS (ADMIN) ----------------

def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


@app.route("/api/system/status")
@admin_required
def api_system_status():
    ev_dir = Path(str(engine.settings.get("evidence_dir", LOGS_DIR / "snapshots")))
    ev_dir.mkdir(parents=True, exist_ok=True)
    disk = shutil.disk_usage(str(ev_dir))
    vm = psutil.virtual_memory()
    gpu_info = {"available": torch.cuda.is_available(), "name": "CPU Mode", "memory_used_mb": 0, "memory_total_mb": 0}
    if torch.cuda.is_available():
        try:
            gpu_info["name"] = torch.cuda.get_device_name(0)
            gpu_info["memory_used_mb"] = round(torch.cuda.memory_allocated(0) / (1024 * 1024), 1)
            gpu_info["memory_total_mb"] = round(torch.cuda.get_device_properties(0).total_memory / (1024 * 1024), 1)
        except Exception:
            pass

    uptime_sec = int(time.time() - SERVER_START_TIME)
    return jsonify({
        "ok": True,
        "uptime_sec": uptime_sec,
        "cpu_percent": psutil.cpu_percent(interval=0.1),
        "ram": {
            "percent": vm.percent,
            "used_gb": round(vm.used / (1024 ** 3), 2),
            "total_gb": round(vm.total / (1024 ** 3), 2),
        },
        "gpu": gpu_info,
        "evidence": {
            "dir": str(ev_dir),
            "used_mb": round(_dir_size_bytes(ev_dir) / (1024 * 1024), 2),
            "disk_free_gb": round(disk.free / (1024 ** 3), 2),
            "disk_total_gb": round(disk.total / (1024 ** 3), 2),
        },
        "database": {
            "path": str(db.DB_PATH),
            "size_kb": round(db.get_db_size_bytes() / 1024, 1),
        },
        "model_version": engine.active_model_path.name,
        "cameras": [w.status_dict() for w in engine.cameras.values()],
        "recent_errors": list(recent_errors_buf),
    })


@app.route("/api/system/log_download")
@admin_required
def api_system_log_download():
    content = SYSTEM_LOG_PATH.read_text(encoding="utf-8", errors="replace") if SYSTEM_LOG_PATH.exists() else "No logs yet.\n"
    return Response(
        content,
        mimetype="text/plain; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=smart_traffic_system.log"},
    )


# ---------------- 8. USERS & AUDIT (ADMIN) ----------------

@app.route("/api/users")
@admin_required
def api_users():
    return jsonify({"ok": True, "users": db.list_users()})


@app.route("/api/users/password", methods=["POST"])
@admin_required
def api_users_password():
    data = request.get_json(silent=True) or {}
    username = str(data.get("username", "")).strip()
    new_pw = str(data.get("new_password", ""))
    if username not in ("admin", "viewer"):
        return jsonify({"ok": False, "error": "ไม่พบบัญชีที่ระบุ"}), 400
    if len(new_pw) < 6:
        return jsonify({"ok": False, "error": "รหัสผ่านใหม่ต้องมีอย่างน้อย 6 ตัวอักษร"}), 400
    db.change_user_password(username, new_pw)
    user = _current_user()
    db.add_audit_log(user["username"], "CHANGE_PASSWORD", username, f"เปลี่ยนรหัสผ่านบัญชี {username}", "info", _client_ip())
    return jsonify({"ok": True})


@app.route("/api/users/unlock", methods=["POST"])
@admin_required
def api_users_unlock():
    data = request.get_json(silent=True) or {}
    username = str(data.get("username", "")).strip()
    if not db.unlock_user(username):
        return jsonify({"ok": False, "error": "ไม่พบบัญชีที่ระบุ"}), 404
    user = _current_user()
    db.add_audit_log(user["username"], "UNLOCK_USER", username, f"ปลดล็อกบัญชี {username}", "info", _client_ip())
    return jsonify({"ok": True})


@app.route("/api/audit")
@admin_required
def api_audit():
    search = request.args.get("search", "").strip()
    status = request.args.get("status", "").strip()
    return jsonify({"ok": True, "logs": db.query_audit_logs(search=search, status=status)})


@app.route("/api/audit/clear", methods=["POST"])
@admin_required
def api_audit_clear():
    count = db.clear_audit_logs()
    user = _current_user()
    db.add_audit_log(user["username"], "CLEAR_AUDIT_LOG", "audit_logs", f"ล้างประวัติเก่า {count} รายการ", "info", _client_ip())
    return jsonify({"ok": True})


# ---------------- 9. SETTINGS (ADMIN) ----------------

def _mask_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    return dict(cfg)


def _validate_settings(raw: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    errors: list[str] = []
    out: dict[str, Any] = {}

    try:
        conf = float(raw.get("conf_threshold", 0.45))
        if not (0.1 <= conf <= 1.0):
            errors.append("Confidence threshold ต้องอยู่ระหว่าง 0.1 ถึง 1.0")
        out["conf_threshold"] = round(conf, 2)
    except (TypeError, ValueError):
        errors.append("Confidence threshold ต้องเป็นตัวเลข")

    try:
        imgsz = int(raw.get("imgsz", 640))
        if imgsz not in (320, 480, 640, 960, 1280):
            errors.append("ขนาดภาพต้องเป็น 320, 480, 640, 960 หรือ 1280")
        out["imgsz"] = imgsz
    except (TypeError, ValueError):
        errors.append("ขนาดภาพไม่ถูกต้อง")

    try:
        fskip = int(raw.get("frame_skip", 1))
        if not (1 <= fskip <= 15):
            errors.append("ความถี่ข้ามเฟรมต้องอยู่ระหว่าง 1 ถึง 15")
        out["frame_skip"] = fskip
    except (TypeError, ValueError):
        errors.append("ความถี่ข้ามเฟรมไม่ถูกต้อง")

    out["dual_model"] = bool(raw.get("dual_model", True))

    try:
        cd = float(raw.get("cooldown_sec", 10.0))
        if not (0 <= cd <= 300):
            errors.append("Cooldown ต้องอยู่ระหว่าง 0 ถึง 300 วินาที")
        out["cooldown_sec"] = cd
    except (TypeError, ValueError):
        errors.append("Cooldown ต้องเป็นตัวเลข")

    ev_dir = str(raw.get("evidence_dir", "")).strip()
    if not ev_dir:
        errors.append("กรุณาระบุโฟลเดอร์เก็บหลักฐาน")
    else:
        out["evidence_dir"] = ev_dir

    try:
        ret_days = int(raw.get("retention_days", 30))
        if not (1 <= ret_days <= 3650):
            errors.append("จำนวนวันเก็บหลักฐานต้องอยู่ระหว่าง 1 ถึง 3650 วัน")
        out["retention_days"] = ret_days
    except (TypeError, ValueError):
        errors.append("จำนวนวันเก็บหลักฐานไม่ถูกต้อง")

    try:
        timeout_min = int(raw.get("session_timeout_min", 60))
        if not (1 <= timeout_min <= 1440):
            errors.append("Session timeout ต้องอยู่ระหว่าง 1 ถึง 1440 นาที")
        out["session_timeout_min"] = timeout_min
    except (TypeError, ValueError):
        errors.append("Session timeout ไม่ถูกต้อง")

    out["web_notify_popup"] = bool(raw.get("web_notify_popup", True))
    out["web_notify_sound"] = bool(raw.get("web_notify_sound", False))
    try:
        dur = int(raw.get("web_notify_duration_sec", 4))
        if not (1 <= dur <= 30):
            errors.append("ระยะเวลาป๊อปอัปแจ้งเตือนต้องอยู่ระหว่าง 1 ถึง 30 วินาที")
        out["web_notify_duration_sec"] = dur
    except (TypeError, ValueError):
        errors.append("ระยะเวลาแจ้งเตือนไม่ถูกต้อง")

    # Local-only mode: force external notifications off
    out["line_enabled"] = False
    out["line_token"] = ""
    out["telegram_enabled"] = False
    out["telegram_bot_token"] = ""
    out["telegram_chat_id"] = ""

    cams = raw.get("cameras", [])
    if not isinstance(cams, list) or len(cams) == 0:
        errors.append("ต้องมีข้อมูลกล้องอย่างน้อย 1 ตัว")
    else:
        clean_cams = []
        for idx, c in enumerate(cams[:4], start=1):
            cid = str(c.get("id") or f"cam-{idx}").strip()
            cname = str(c.get("name", "")).strip()
            if not cname:
                errors.append(f"กรุณาระบุชื่อกล้อง #{idx}")
            clean_cams.append({
                "id": cid,
                "name": cname or f"กล้อง #{idx}",
                "location": str(c.get("location", "")).strip(),
                "source": str(c.get("source", "")).strip(),
                "enabled": bool(c.get("enabled", False)),
            })
        out["cameras"] = clean_cams

    if errors:
        return None, errors
    return out, []


@app.route("/api/settings", methods=["GET", "POST"])
@admin_required
def api_settings():
    if request.method == "GET":
        return jsonify({"ok": True, "settings": _mask_settings(engine.settings)})

    raw = request.get_json(silent=True) or {}
    clean, errors = _validate_settings(raw)
    if errors or clean is None:
        return jsonify({"ok": False, "error": " · ".join(errors), "errors": errors}), 400

    saved = db.save_settings(clean)
    engine.apply_settings(saved)
    db.cleanup_old_evidence(saved["retention_days"], saved["evidence_dir"])
    user = _current_user()
    db.add_audit_log(user["username"], "UPDATE_SETTINGS", "settings", "บันทึกและใช้งานการตั้งค่าระบบใหม่", "info", _client_ip())
    return jsonify({"ok": True, "settings": _mask_settings(saved)})


@app.route("/api/settings/reset", methods=["POST"])
@admin_required
def api_settings_reset():
    saved = db.reset_settings()
    engine.apply_settings(saved)
    user = _current_user()
    db.add_audit_log(user["username"], "RESET_SETTINGS", "settings", "คืนค่าเริ่มต้นระบบ", "info", _client_ip())
    return jsonify({"ok": True, "settings": _mask_settings(saved)})


@app.route("/api/notify/test", methods=["POST"])
@admin_required
def api_notify_test():
    return jsonify({"ok": False, "error": "ปิดใช้งานการแจ้งเตือนภายนอก (โหมดใช้งานเฉพาะในเครื่อง Local Only)"}), 400


def _is_port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


if __name__ == "__main__":
    HOST = "127.0.0.1"
    PORT = 5050
    LOCAL_URL = f"http://{HOST}:{PORT}"
    no_browser = "--no-browser" in sys.argv

    if _is_port_in_use(HOST, PORT):
        print(f"[AI] Server is already running at {LOCAL_URL}")
        if not no_browser:
            webbrowser.open(LOCAL_URL)
    else:
        print(f"[AI] Starting Smart Traffic AI (Local Only) on {LOCAL_URL}")
        if not no_browser:
            threading.Timer(1.2, lambda: webbrowser.open(LOCAL_URL)).start()
        app.run(host=HOST, port=PORT, debug=False, threaded=True)
