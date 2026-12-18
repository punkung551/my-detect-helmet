"""Multi-camera detection engine and image/video analyzer (Local-Only Mode)."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from ultralytics import YOLO

import db

BASE_DIR = Path(__file__).resolve().parent
MODELS_DIR = BASE_DIR / "models"
COCO_MODEL_PATH = MODELS_DIR / "yolov8n.pt"

PERSON_CLASS = 0
MOTORCYCLE_CLASS = 3

# BGR colors
COLOR_GREEN = (94, 197, 34)
COLOR_RED = (68, 68, 239)
COLOR_BLUE = (246, 130, 59)
COLOR_ORANGE = (22, 115, 249)

logger = logging.getLogger("smart_traffic")


def list_available_models() -> list[str]:
    pts = sorted(p.name for p in MODELS_DIR.glob("*.pt") if p.name != COCO_MODEL_PATH.name)
    if not pts and COCO_MODEL_PATH.exists():
        pts = [COCO_MODEL_PATH.name]
    return pts


def _pick_initial_model() -> Path:
    default = MODELS_DIR / "best.pt"
    if default.exists():
        return default
    avail = list_available_models()
    if avail:
        return MODELS_DIR / avail[0]
    raise FileNotFoundError(f"ไม่พบไฟล์โมเดล .pt ใน {MODELS_DIR}")


def send_external_notification(cfg: dict[str, Any], message: str, image_bytes: bytes | None = None) -> dict[str, Any]:
    """External notifications disabled for local-only mode."""
    return {"status": "disabled_local_only"}


class CameraWorker:
    """Worker thread for a single live camera/local video stream."""

    def __init__(self, engine: "DetectionEngine", cam_cfg: dict[str, Any]) -> None:
        self.engine = engine
        self.cam_id = cam_cfg["id"]
        self.name = cam_cfg.get("name", self.cam_id)
        self.location = cam_cfg.get("location", "")
        self.source = str(cam_cfg.get("source", "")).strip()
        self.enabled = bool(cam_cfg.get("enabled", False))

        self.online = False
        self.status_text = "ปิดใช้งาน" if not self.enabled else "รอเชื่อมต่อ"
        self.fps = 0.0
        self.inference_ms = 0.0
        self.last_frame_at = "-"
        self.reconnect_count = 0
        self.latest_jpg: bytes | None = None
        self.frame_cond = threading.Condition()
        self.counts = {"helmet": 0, "no_helmet": 0, "riders": 0, "bikes": 0}

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self.stop()
        if not self.enabled or not self.source:
            self.online = False
            self.status_text = "ปิดใช้งาน" if not self.enabled else "ยังไม่ระบุแหล่งสัญญาณ"
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name=f"cam-{self.cam_id}")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
        self.online = False
        self.fps = 0.0
        if self.enabled:
            self.status_text = "หยุดทำงาน"
        else:
            self.status_text = "ปิดใช้งาน"
        with self.frame_cond:
            self.frame_cond.notify_all()

    def reconnect(self) -> None:
        self.reconnect_count += 1
        logger.info("Manual reconnect requested for %s (%s)", self.cam_id, self.name)
        self.start()

    def _open_capture(self) -> cv2.VideoCapture:
        src: int | str = int(self.source) if self.source.isdigit() else self.source
        return cv2.VideoCapture(src)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            cap = self._open_capture()
            if not cap.isOpened():
                cap.release()
                self.online = False
                self.status_text = "หลุดการเชื่อมต่อ"
                self.fps = 0.0
                if self._stop_event.wait(3.0):
                    break
                self.reconnect_count += 1
                continue

            self.online = True
            self.status_text = "กำลังตรวจจับ"
            prev_t = time.perf_counter()
            frame_idx = 0
            try:
                while not self._stop_event.is_set():
                    ok, frame = cap.read()
                    if not ok:
                        self.online = False
                        self.status_text = "หลุดการเชื่อมต่อ"
                        break
                    frame_idx += 1
                    skip_n = max(1, int(self.engine.settings.get("frame_skip", 1)))
                    if skip_n > 1 and (frame_idx % skip_n != 0):
                        continue

                    annotated, _, counts, ms = self.engine.infer_frame(
                        frame,
                        camera_id=self.cam_id,
                        camera_name=self.name,
                        camera_location=self.location,
                        source_name=f"{self.name} ({self.location})" if self.location else self.name,
                    )
                    h, w = annotated.shape[:2]
                    if w > 960:
                        annotated = cv2.resize(annotated, (960, int(h * 960 / w)))
                    ok_jpg, buf = cv2.imencode(".jpg", annotated, [cv2.IMWRITE_JPEG_QUALITY, 80])
                    if ok_jpg:
                        now_t = time.perf_counter()
                        dt = max(1e-4, now_t - prev_t)
                        prev_t = now_t
                        self.latest_jpg = buf.tobytes()
                        self.fps = round(1.0 / dt, 1)
                        self.inference_ms = ms
                        self.counts = counts
                        self.last_frame_at = datetime.now().strftime("%H:%M:%S")
                        with self.frame_cond:
                            self.frame_cond.notify_all()
            finally:
                cap.release()

            if not self._stop_event.is_set():
                self.reconnect_count += 1
                if self._stop_event.wait(2.5):
                    break

    def status_dict(self) -> dict[str, Any]:
        return {
            "id": self.cam_id,
            "name": self.name,
            "location": self.location,
            "source": self.source,
            "enabled": self.enabled,
            "online": self.online,
            "status_text": self.status_text,
            "fps": self.fps,
            "inference_ms": self.inference_ms,
            "last_frame_at": self.last_frame_at,
            "reconnect_count": self.reconnect_count,
            "counts": dict(self.counts),
        }


class DetectionEngine:
    """Central YOLO inference, multi-camera manager, and video upload processor."""

    def __init__(self) -> None:
        self.infer_lock = threading.Lock()
        self.state_lock = threading.Lock()
        self.active_model_path = _pick_initial_model()
        logger.info("Loading helmet model: %s", self.active_model_path)
        self.helmet_model = YOLO(str(self.active_model_path))
        self.coco_model = YOLO(str(COCO_MODEL_PATH)) if COCO_MODEL_PATH.exists() else None
        self.settings: dict[str, Any] = db.get_settings()

        # Per (camera_id, cls) cooldown timestamps
        self._last_log_ts: dict[tuple[str, str], float] = {}
        self.recent_errors: list[dict[str, str]] = []
        self.latest_alert_event: dict[str, Any] | None = None

        # Multi-camera workers
        self.cameras: dict[str, CameraWorker] = {}

        # Uploaded video stream state
        self.video_running = False
        self.video_label = "พร้อมใช้งาน"
        self.video_fps = 0.0
        self.video_ms = 0.0
        self.video_frame_current = 0
        self.video_frame_total = 0
        self.video_latest_jpg: bytes | None = None
        self.video_cond = threading.Condition()
        self._video_stop = threading.Event()
        self._video_thread: threading.Thread | None = None
        self._video_upload_path: Path | None = None

    def start_configured_cameras(self) -> None:
        self.apply_settings(self.settings)

    def apply_settings(self, new_cfg: dict[str, Any]) -> None:
        self.settings = new_cfg
        ev_dir = Path(str(new_cfg.get("evidence_dir", BASE_DIR / "logs" / "snapshots")))
        ev_dir.mkdir(parents=True, exist_ok=True)

        cam_list = new_cfg.get("cameras", [])
        desired_ids = {c["id"] for c in cam_list}

        for cid in list(self.cameras.keys()):
            if cid not in desired_ids:
                self.cameras[cid].stop()
                del self.cameras[cid]

        for c in cam_list:
            cid = c["id"]
            existing = self.cameras.get(cid)
            if existing:
                changed = (
                    existing.source != str(c.get("source", "")).strip()
                    or existing.enabled != bool(c.get("enabled", False))
                )
                existing.name = c.get("name", cid)
                existing.location = c.get("location", "")
                if changed:
                    existing.source = str(c.get("source", "")).strip()
                    existing.enabled = bool(c.get("enabled", False))
                    existing.start()
            else:
                worker = CameraWorker(self, c)
                self.cameras[cid] = worker
                worker.start()

    def stop_all(self) -> None:
        for w in self.cameras.values():
            w.stop()
        self.stop_video()

    def switch_model(self, filename: str) -> tuple[bool, str]:
        target = (MODELS_DIR / filename).resolve()
        if target.parent != MODELS_DIR.resolve() or not target.exists() or target.suffix.lower() != ".pt":
            return False, "ไม่พบไฟล์โมเดลที่เลือกในโฟลเดอร์ models"
        with self.infer_lock:
            self.helmet_model = YOLO(str(target))
            self.active_model_path = target
        logger.info("Switched active model to %s", target.name)
        return True, target.name

    @staticmethod
    def _is_no_helmet(label: str) -> bool:
        low = label.lower().replace("_", " ").replace("-", " ").strip()
        no_tokens = ("without", "no helmet", "nohelmet", "non helmet", "helmetless", "bare", "no hat")
        if any(tok in low for tok in no_tokens):
            return True
        return low in ("head", "no")

    @staticmethod
    def _draw_pill(frame: np.ndarray, text: str, x1: int, y1: int, color: tuple[int, int, int]) -> None:
        font = cv2.FONT_HERSHEY_SIMPLEX
        scale = 0.56
        thickness = 2
        (tw, th), baseline = cv2.getTextSize(text, font, scale, thickness)
        pad_x, pad_y = 8, 5
        bx1 = max(0, x1)
        by2 = max(th + pad_y * 2 + baseline, y1)
        by1 = max(0, by2 - th - pad_y * 2 - baseline)
        bx2 = min(frame.shape[1], bx1 + tw + pad_x * 2)
        cv2.rectangle(frame, (bx1, by1), (bx2, by2), color, -1)
        cv2.putText(
            frame,
            text,
            (bx1 + pad_x, by2 - baseline - pad_y + 2),
            font,
            scale,
            (255, 255, 255),
            thickness,
            cv2.LINE_AA,
        )

    def _save_snapshot_and_db(
        self,
        raw_frame: np.ndarray,
        box: tuple[int, int, int, int],
        camera_id: str,
        camera_name: str,
        camera_location: str,
        cls_key: str,
        label: str,
        conf: float,
        bike_count: int,
        source_name: str,
        force: bool = False,
    ) -> None:
        now = time.time()
        cooldown = float(self.settings.get("cooldown_sec", 10.0))
        key = (camera_id, cls_key)
        with self.state_lock:
            if not force and (now - self._last_log_ts.get(key, 0.0)) < cooldown:
                return
            self._last_log_ts[key] = now

        h, w = raw_frame.shape[:2]
        x1, y1, x2, y2 = box
        pad = 28
        cx1, cy1 = max(0, x1 - pad), max(0, y1 - pad)
        cx2, cy2 = min(w, x2 + pad), min(h, y2 + pad)
        crop = raw_frame[cy1:cy2, cx1:cx2]
        if crop.size == 0:
            return
        if crop.shape[1] > 380:
            crop = cv2.resize(crop, (380, max(1, int(crop.shape[0] * 380 / crop.shape[1]))))
        ok, buf = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 82])
        if not ok:
            return

        ev_dir = Path(str(self.settings.get("evidence_dir", BASE_DIR / "logs" / "snapshots")))
        ev_dir.mkdir(parents=True, exist_ok=True)
        now_dt = datetime.now()
        snap_name = f"{cls_key}_{camera_id}_{now_dt.strftime('%Y%m%d_%H%M%S_%f')[:19]}.jpg"
        snap_bytes = buf.tobytes()
        (ev_dir / snap_name).write_bytes(snap_bytes)

        det_id = db.insert_detection(
            camera_id=camera_id,
            camera_name=camera_name,
            camera_location=camera_location,
            cls=cls_key,
            label=label,
            confidence=conf * 100.0,
            bike_count=bike_count if cls_key == "no_helmet" else 0,
            snapshot_file=snap_name,
            source=source_name,
        )

        if cls_key == "no_helmet":
            alert_payload = {
                "id": det_id,
                "camera_name": camera_name,
                "camera_location": camera_location,
                "confidence": round(conf * 100.0, 1),
                "time": now_dt.strftime("%H:%M:%S"),
            }
            with self.state_lock:
                self.latest_alert_event = alert_payload

    def infer_frame(
        self,
        frame: np.ndarray,
        camera_id: str = "upload",
        camera_name: str = "อัปโหลดไฟล์",
        camera_location: str = "-",
        source_name: str = "upload",
        force_record: bool = False,
    ) -> tuple[np.ndarray, list[dict], dict[str, int], float]:
        raw = frame.copy()
        annotated = frame.copy()
        detections: list[dict] = []

        conf_thr = float(self.settings.get("conf_threshold", 0.45))
        imgsz = int(self.settings.get("imgsz", 640))
        use_dual = bool(self.settings.get("dual_model", True)) and (self.coco_model is not None)

        t0 = time.perf_counter()
        n_helmet = 0
        n_no_helmet = 0
        n_riders = 0
        n_bikes = 0

        with self.infer_lock:
            if use_dual and self.coco_model is not None:
                coco_res = self.coco_model(
                    raw,
                    classes=[PERSON_CLASS, MOTORCYCLE_CLASS],
                    conf=conf_thr,
                    imgsz=imgsz,
                    verbose=False,
                )[0]
                for b in coco_res.boxes:
                    cid = int(b.cls[0])
                    cval = float(b.conf[0])
                    x1, y1, x2, y2 = map(int, b.xyxy[0].tolist())
                    if cid == PERSON_CLASS:
                        n_riders += 1
                        color, tag, cls_key = COLOR_BLUE, f"RIDER {cval * 100:.0f}%", "rider"
                    else:
                        n_bikes += 1
                        color, tag, cls_key = COLOR_ORANGE, f"BIKE {cval * 100:.0f}%", "bike"
                    cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)
                    self._draw_pill(annotated, tag, x1, y1, color)
                    detections.append({
                        "class": cls_key,
                        "label": tag,
                        "confidence": round(cval * 100, 1),
                        "bbox": [x1, y1, x2, y2],
                    })

            helmet_res = self.helmet_model(
                raw,
                conf=conf_thr,
                iou=0.5,
                imgsz=imgsz,
                agnostic_nms=True,
                verbose=False,
            )[0]
            model_names = self.helmet_model.names

        for b in helmet_res.boxes:
            cid = int(b.cls[0])
            cval = float(b.conf[0])
            x1, y1, x2, y2 = map(int, b.xyxy[0].tolist())
            name = str(model_names.get(cid, cid))
            is_violation = self._is_no_helmet(name)

            if is_violation:
                n_no_helmet += 1
                color = COLOR_RED
                pill = f"NO HELMET {cval * 100:.0f}%"
                cls_key = "no_helmet"
            else:
                n_helmet += 1
                color = COLOR_GREEN
                pill = f"WITH HELMET {cval * 100:.0f}%"
                cls_key = "helmet"

            self._save_snapshot_and_db(
                raw,
                (x1, y1, x2, y2),
                camera_id,
                camera_name,
                camera_location,
                cls_key,
                name,
                cval,
                n_bikes,
                source_name,
                force=force_record,
            )

            overlay = annotated.copy()
            cv2.rectangle(overlay, (x1 - 2, y1 - 2), (x2 + 2, y2 + 2), color, 5)
            cv2.addWeighted(overlay, 0.25, annotated, 0.75, 0, annotated)
            cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 3)
            self._draw_pill(annotated, pill, x1, y1, color)

            detections.append({
                "class": cls_key,
                "label": name,
                "confidence": round(cval * 100, 1),
                "bbox": [x1, y1, x2, y2],
            })

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        counts = {"helmet": n_helmet, "no_helmet": n_no_helmet, "riders": n_riders, "bikes": n_bikes}
        return annotated, detections, counts, elapsed_ms

    # ---------------- Uploaded Video Stream ----------------

    def _cleanup_video_file(self) -> None:
        if self._video_upload_path and self._video_upload_path.exists():
            try:
                self._video_upload_path.unlink()
            except OSError:
                pass
            self._video_upload_path = None

    def stop_video(self) -> None:
        self._video_stop.set()
        if self._video_thread and self._video_thread.is_alive() and self._video_thread is not threading.current_thread():
            self._video_thread.join(timeout=2.5)
        self.video_running = False
        self.video_fps = 0.0
        self.video_label = "พร้อมใช้งาน"
        self._cleanup_video_file()
        with self.video_cond:
            self.video_cond.notify_all()

    def start_video(self, path: Path, filename: str) -> tuple[bool, str]:
        self.stop_video()
        self._video_stop.clear()
        self._video_upload_path = path

        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            cap.release()
            self._cleanup_video_file()
            return False, "ไม่สามารถเปิดไฟล์วิดีโอได้"

        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        self.video_running = True
        self.video_label = f"วิดีโอ: {filename}"
        self.video_frame_current = 0
        self.video_frame_total = max(0, total_frames)

        def _loop() -> None:
            prev_t = time.perf_counter()
            raw_idx = 0
            try:
                while not self._video_stop.is_set():
                    ok, frame = cap.read()
                    if not ok:
                        break
                    raw_idx += 1
                    skip_n = max(1, int(self.settings.get("frame_skip", 1)))
                    if skip_n > 1 and (raw_idx % skip_n != 0):
                        self.video_frame_current = raw_idx
                        continue

                    annotated, _, _, ms = self.infer_frame(
                        frame,
                        camera_id="video-upload",
                        camera_name="ไฟล์วิดีโอ",
                        camera_location=filename,
                        source_name=f"วิดีโอ: {filename}",
                    )
                    h, w = annotated.shape[:2]
                    if w > 1280:
                        annotated = cv2.resize(annotated, (1280, int(h * 1280 / w)))
                    ok_jpg, buf = cv2.imencode(".jpg", annotated, [cv2.IMWRITE_JPEG_QUALITY, 82])
                    if ok_jpg:
                        now_t = time.perf_counter()
                        dt = max(1e-4, now_t - prev_t)
                        prev_t = now_t
                        self.video_latest_jpg = buf.tobytes()
                        self.video_fps = round(1.0 / dt, 1)
                        self.video_ms = ms
                        self.video_frame_current = raw_idx
                        with self.video_cond:
                            self.video_cond.notify_all()
                    time.sleep(0.01)
            finally:
                cap.release()
                self.video_running = False
                self.video_fps = 0.0
                if not self._video_stop.is_set():
                    self.video_label = f"ประมวลผลวิดีโอเสร็จสิ้น ({self.video_frame_current} เฟรม)"
                with self.video_cond:
                    self.video_cond.notify_all()

        self._video_thread = threading.Thread(target=_loop, daemon=True)
        self._video_thread.start()
        return True, "started"
