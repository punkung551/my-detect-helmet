"""Model evaluation metrics reader for data/model/results.csv and eval_meta.json."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from db import MODEL_DATA_DIR

RESULTS_CSV_PATH = MODEL_DATA_DIR / "results.csv"
EVAL_META_PATH = MODEL_DATA_DIR / "eval_meta.json"

DEFAULT_META: dict[str, Any] = {
    "source_note": "ข้อมูลอ้างอิงจากชุดทดสอบตั้งต้น (สามารถอัปโหลด results.csv จากการเทรนใหม่ได้)",
    "per_class": [
        {"class": "With Helmet", "precision": 0.955, "recall": 0.936, "f1": 0.945, "map50": 0.955, "map50_95": 0.775, "support": 142},
        {"class": "Without Helmet", "precision": 0.907, "recall": 0.950, "f1": 0.928, "map50": 0.967, "map50_95": 0.738, "support": 134},
    ],
    "confusion_matrix": {
        "labels": ["With Helmet", "Without Helmet", "Background"],
        "matrix": [
            [133, 5, 4],
            [4, 127, 3],
            [6, 8, 0],
        ],
    },
    "lighting_tests": [
        {"condition": "แสงปกติ (กลางวัน)", "samples": 120, "precision": 0.952, "recall": 0.958, "map50": 0.968, "note": "ความแม่นยำสูงสุด"},
        {"condition": "แสงน้อย / กลางคืน", "samples": 60, "precision": 0.884, "recall": 0.867, "map50": 0.891, "note": "มีนอยส์และภาพเบลอเล็กน้อย"},
        {"condition": "แสงจ้า (แดดจัด)", "samples": 50, "precision": 0.921, "recall": 0.910, "map50": 0.934, "note": "สะท้อนหมวกสีขาวเล็กน้อย"},
        {"condition": "ย้อนแสง (Backlight)", "samples": 46, "precision": 0.865, "recall": 0.848, "map50": 0.872, "note": "แนะนำเปิด imgsz 960+"},
    ],
}


def ensure_default_meta() -> None:
    MODEL_DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not EVAL_META_PATH.exists():
        EVAL_META_PATH.write_text(json.dumps(DEFAULT_META, ensure_ascii=False, indent=2), encoding="utf-8")


def _safe_float(row: dict[str, str], keys: tuple[str, ...], default: float = 0.0) -> float:
    for k in keys:
        if k in row and row[k] not in (None, ""):
            try:
                return float(str(row[k]).strip())
            except ValueError:
                pass
    return default


def parse_results_csv(csv_path: Path = RESULTS_CSV_PATH) -> dict[str, Any]:
    """Parse Ultralytics YOLOv8 results.csv into epoch series + best/final metrics."""
    if not csv_path.exists():
        return {"has_csv": False, "epochs": [], "summary": None}

    epochs: list[dict[str, Any]] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames:
            reader.fieldnames = [h.strip() for h in reader.fieldnames]
        for idx, raw_row in enumerate(reader, start=1):
            row = {k.strip(): (v.strip() if isinstance(v, str) else v) for k, v in raw_row.items() if k}
            ep = int(_safe_float(row, ("epoch",), float(idx)))
            p = _safe_float(row, ("metrics/precision(B)", "metrics/precision", "precision"))
            r = _safe_float(row, ("metrics/recall(B)", "metrics/recall", "recall"))
            f1 = round((2 * p * r / (p + r)), 4) if (p + r) > 0 else 0.0
            map50 = _safe_float(row, ("metrics/mAP50(B)", "metrics/mAP50", "mAP50"))
            map50_95 = _safe_float(row, ("metrics/mAP50-95(B)", "metrics/mAP50-95", "mAP50-95"))
            t_loss = (
                _safe_float(row, ("train/box_loss",))
                + _safe_float(row, ("train/cls_loss",))
                + _safe_float(row, ("train/dfl_loss",))
            )
            v_loss = (
                _safe_float(row, ("val/box_loss",))
                + _safe_float(row, ("val/cls_loss",))
                + _safe_float(row, ("val/dfl_loss",))
            )
            epochs.append({
                "epoch": ep,
                "precision": round(p, 4),
                "recall": round(r, 4),
                "f1": f1,
                "map50": round(map50, 4),
                "map50_95": round(map50_95, 4),
                "train_loss": round(t_loss, 4),
                "val_loss": round(v_loss, 4),
            })

    if not epochs:
        return {"has_csv": False, "epochs": [], "summary": None}

    best = max(epochs, key=lambda x: x["map50"])
    return {
        "has_csv": True,
        "epochs": epochs,
        "summary": {
            "total_epochs": len(epochs),
            "best_epoch": best["epoch"],
            "precision": best["precision"],
            "recall": best["recall"],
            "f1": best["f1"],
            "map50": best["map50"],
            "map50_95": best["map50_95"],
        },
    }


def get_model_performance(active_model_name: str, model_classes: dict[str, str], model_size_mb: float) -> dict[str, Any]:
    ensure_default_meta()
    csv_data = parse_results_csv(RESULTS_CSV_PATH)
    try:
        meta = json.loads(EVAL_META_PATH.read_text(encoding="utf-8"))
    except Exception:
        meta = DEFAULT_META

    summary = csv_data["summary"]
    if summary is None:
        # Compute overall summary from per_class baseline metadata
        pc = meta.get("per_class", [])
        if pc:
            n = len(pc)
            p = round(sum(x["precision"] for x in pc) / n, 3)
            r = round(sum(x["recall"] for x in pc) / n, 3)
            f1 = round((2 * p * r / (p + r)), 3) if (p + r) > 0 else 0.0
            summary = {
                "total_epochs": 0,
                "best_epoch": "-",
                "precision": p,
                "recall": r,
                "f1": f1,
                "map50": round(sum(x["map50"] for x in pc) / n, 3),
                "map50_95": round(sum(x["map50_95"] for x in pc) / n, 3),
            }
        else:
            summary = {"total_epochs": 0, "best_epoch": "-", "precision": 0, "recall": 0, "f1": 0, "map50": 0, "map50_95": 0}

    return {
        "has_csv": csv_data["has_csv"],
        "csv_filename": RESULTS_CSV_PATH.name if csv_data["has_csv"] else None,
        "summary": summary,
        "epochs": csv_data["epochs"],
        "per_class": meta.get("per_class", []),
        "confusion_matrix": meta.get("confusion_matrix", {}),
        "lighting_tests": meta.get("lighting_tests", []),
        "source_note": meta.get("source_note", ""),
        "model_info": {
            "filename": active_model_name,
            "size_mb": round(model_size_mb, 2),
            "classes": model_classes,
            "framework": "Ultralytics YOLOv8",
        },
    }
