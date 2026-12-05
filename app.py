from __future__ import annotations

import csv
import importlib.util
import json
import shutil
import threading
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from cv_pipeline.config import (
    ADAPTIVE_SIGNAL_DEFAULTS,
    DEFAULT_METERS_PER_PIXEL,
    DEFAULT_ROI_ZONES_NORMALIZED,
    NEPAL_IMPACT_CONSTANTS,
    PCU_WEIGHTS,
    compute_adaptive_green_time,
)
from data.generate_sample_data import DEFAULT_SAMPLE_CSV, generate_kathmandu_24h_dataset

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DATA_DIR = BASE_DIR / "data"
UPLOADS_DIR = BASE_DIR / "uploads"
OUTPUTS_DIR = BASE_DIR / "outputs"

TELEMETRY_VIDEO_CSV = DATA_DIR / "telemetry.csv"
VIDEO_SUMMARY_JSON = DATA_DIR / "video_summary.json"

_jobs_lock = threading.Lock()
_cv_jobs: Dict[str, Dict[str, Any]] = {}


def _check_module_available(module_name: str) -> bool:
    return importlib.util.find_spec(module_name) is not None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    if not DEFAULT_SAMPLE_CSV.exists():
        generate_kathmandu_24h_dataset(DEFAULT_SAMPLE_CSV)
    yield


app = FastAPI(
    title="Nepal Smart Traffic Light System",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

STATIC_DIR.mkdir(parents=True, exist_ok=True)
OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
app.mount("/outputs", StaticFiles(directory=str(OUTPUTS_DIR)), name="outputs")


def _load_video_summary() -> Optional[Dict[str, Any]]:
    if not VIDEO_SUMMARY_JSON.exists():
        return None
    try:
        with VIDEO_SUMMARY_JSON.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def _read_telemetry_rows(csv_path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not csv_path.exists():
        return rows
    with csv_path.open("r", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            try:
                rows.append(
                    {
                        "timestamp_sec": int(float(row["timestamp_sec"])),
                        "zone": row["zone"],
                        "motorcycles": int(float(row["motorcycles"])),
                        "cars": int(float(row["cars"])),
                        "buses": int(float(row["buses"])),
                        "trucks": int(float(row["trucks"])),
                        "total_vehicles": int(float(row["total_vehicles"])),
                        "pcu_load": float(row["pcu_load"]),
                        "avg_speed_kmh": float(row["avg_speed_kmh"]),
                    }
                )
            except (KeyError, ValueError):
                continue
    return rows


def _format_hour_label(hour: int) -> str:
    return f"{hour:02d}:00"


def _format_sec_label(sec: int) -> str:
    mins, rem = divmod(sec, 60)
    return f"{mins:02d}:{rem:02d}"


def _build_analytics_payload(rows: List[Dict[str, Any]], source: str) -> Dict[str, Any]:
    if not rows:
        return {
            "available": False,
            "source": source,
            "message": "No telemetry data available for this source yet.",
        }

    max_ts = max(r["timestamp_sec"] for r in rows)
    is_24h = source == "sample" or max_ts >= 3600

    class_totals = {"motorcycles": 0, "cars": 0, "buses": 0, "trucks": 0}
    zone_agg: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"vehicles": 0, "pcu_sum": 0.0, "speed_sum": 0.0, "speed_n": 0, "samples": 0}
    )

    if is_24h:
        bucket_size = 3600
    else:
        bucket_size = 1 if max_ts <= 90 else max(1, int(round(max_ts / 60)))

    per_ts: Dict[int, Dict[str, Any]] = defaultdict(
        lambda: {
            "motorcycles": 0,
            "cars": 0,
            "buses": 0,
            "trucks": 0,
            "total_vehicles": 0,
            "pcu_load": 0.0,
            "speeds": [],
        }
    )

    for r in rows:
        ts = r["timestamp_sec"]
        slot = per_ts[ts]
        slot["motorcycles"] += r["motorcycles"]
        slot["cars"] += r["cars"]
        slot["buses"] += r["buses"]
        slot["trucks"] += r["trucks"]
        slot["total_vehicles"] += r["total_vehicles"]
        slot["pcu_load"] += r["pcu_load"]
        if r["avg_speed_kmh"] > 0:
            slot["speeds"].append(r["avg_speed_kmh"])

        class_totals["motorcycles"] += r["motorcycles"]
        class_totals["cars"] += r["cars"]
        class_totals["buses"] += r["buses"]
        class_totals["trucks"] += r["trucks"]

        z = zone_agg[r["zone"]]
        z["vehicles"] += r["total_vehicles"]
        z["pcu_sum"] += r["pcu_load"]
        z["samples"] += 1
        if r["avg_speed_kmh"] > 0:
            z["speed_sum"] += r["avg_speed_kmh"]
            z["speed_n"] += 1

    buckets: Dict[int, Dict[str, Any]] = defaultdict(
        lambda: {
            "veh_sum": 0.0,
            "pcu_sum": 0.0,
            "speed_sum": 0.0,
            "speed_n": 0,
            "count": 0,
            "bikes": 0,
            "cars": 0,
            "buses": 0,
            "trucks": 0,
        }
    )

    speed_density_points: List[Dict[str, float]] = []
    sorted_timestamps = sorted(per_ts.keys())
    scatter_stride = max(1, len(sorted_timestamps) // 120)

    for idx, ts in enumerate(sorted_timestamps):
        slot = per_ts[ts]
        b_key = ts // bucket_size
        b = buckets[b_key]
        b["veh_sum"] += slot["total_vehicles"]
        b["pcu_sum"] += slot["pcu_load"]
        b["bikes"] += slot["motorcycles"]
        b["cars"] += slot["cars"]
        b["buses"] += slot["buses"]
        b["trucks"] += slot["trucks"]
        b["count"] += 1
        if slot["speeds"]:
            mean_sp = sum(slot["speeds"]) / len(slot["speeds"])
            b["speed_sum"] += mean_sp
            b["speed_n"] += 1
            if idx % scatter_stride == 0 and slot["pcu_load"] > 0:
                speed_density_points.append(
                    {
                        "pcu": round(slot["pcu_load"], 2),
                        "speed_kmh": round(mean_sp, 2),
                        "vehicles": slot["total_vehicles"],
                        "label": _format_hour_label(ts // 3600) if is_24h else _format_sec_label(ts),
                    }
                )

    time_labels: List[str] = []
    volume_series: List[float] = []
    pcu_series: List[float] = []
    speed_series: List[float] = []

    for b_key in sorted(buckets.keys()):
        b = buckets[b_key]
        n = max(1, b["count"])
        label = _format_hour_label(b_key % 24) if is_24h else _format_sec_label(b_key * bucket_size)
        avg_veh = round(b["veh_sum"] / n, 1)
        avg_pcu = round(b["pcu_sum"] / n, 1)
        avg_sp = round(b["speed_sum"] / b["speed_n"], 1) if b["speed_n"] > 0 else 0.0

        time_labels.append(label)
        volume_series.append(avg_veh)
        pcu_series.append(avg_pcu)
        speed_series.append(avg_sp)

    total_all_veh = sum(class_totals.values()) or 1
    motorbike_share_pct = round((class_totals["motorcycles"] / total_all_veh) * 100.0, 1)

    peak_idx = max(range(len(pcu_series)), key=lambda i: pcu_series[i]) if pcu_series else 0
    peak_label = time_labels[peak_idx] if time_labels else "N/A"
    peak_pcu = pcu_series[peak_idx] if pcu_series else 0.0
    peak_speed = speed_series[peak_idx] if speed_series else 0.0

    congestion_threshold = peak_pcu * 0.72
    peak_windows = [
        time_labels[i] for i, val in enumerate(pcu_series) if val >= congestion_threshold and val > 0
    ]

    zones_summary = []
    for z_name, z_data in zone_agg.items():
        avg_z_pcu = round(z_data["pcu_sum"] / max(1, z_data["samples"]), 2)
        avg_z_speed = round(z_data["speed_sum"] / z_data["speed_n"], 1) if z_data["speed_n"] > 0 else 0.0
        zones_summary.append(
            {
                "zone": z_name,
                "avg_pcu": avg_z_pcu,
                "avg_speed_kmh": avg_z_speed,
                "recommended_green_sec": compute_adaptive_green_time(avg_z_pcu),
            }
        )

    if is_24h:
        scale_factor = 3.2
        daily_by_class = {
            "motorcycle": int(round(class_totals["motorcycles"] * scale_factor)),
            "car": int(round(class_totals["cars"] * scale_factor)),
            "bus": int(round(class_totals["buses"] * scale_factor)),
            "truck": int(round(class_totals["trucks"] * scale_factor)),
        }
    else:
        obs_duration_sec = max(10, max_ts + 1)
        day_scale = (14.0 * 3600.0) / float(obs_duration_sec)
        dwell_factor = 6.0
        daily_by_class = {
            "motorcycle": int(round((class_totals["motorcycles"] / dwell_factor) * day_scale)),
            "car": int(round((class_totals["cars"] / dwell_factor) * day_scale)),
            "bus": int(round((class_totals["buses"] / dwell_factor) * day_scale)),
            "truck": int(round((class_totals["trucks"] / dwell_factor) * day_scale)),
        }

    daily_total_vehicles = sum(daily_by_class.values())
    wait_saved_per_veh_sec = (
        NEPAL_IMPACT_CONSTANTS["avg_fixed_wait_sec_baseline"]
        * NEPAL_IMPACT_CONSTANTS["adaptive_wait_reduction_ratio"]
    )

    idle_rates = NEPAL_IMPACT_CONSTANTS["idle_fuel_l_per_hr"]
    pax_map = NEPAL_IMPACT_CONSTANTS["avg_passengers_per_vehicle"]

    daily_fuel_saved_liters = 0.0
    daily_commuter_hours_saved = 0.0
    for cls_key, count in daily_by_class.items():
        veh_hours_saved = (count * wait_saved_per_veh_sec) / 3600.0
        daily_fuel_saved_liters += veh_hours_saved * idle_rates[cls_key]
        daily_commuter_hours_saved += veh_hours_saved * pax_map[cls_key]

    fuel_price = NEPAL_IMPACT_CONSTANTS["fuel_price_npr_per_liter"]
    co2_per_l = NEPAL_IMPACT_CONSTANTS["co2_kg_per_liter"]

    daily_npr_saved = daily_fuel_saved_liters * fuel_price
    daily_co2_kg_avoided = daily_fuel_saved_liters * co2_per_l

    impact = {
        "estimated_daily_vehicles": daily_total_vehicles,
        "avg_wait_saved_sec_per_vehicle": round(wait_saved_per_veh_sec, 1),
        "daily": {
            "commuter_hours_saved": round(daily_commuter_hours_saved, 1),
            "fuel_saved_liters": round(daily_fuel_saved_liters, 1),
            "fuel_saved_npr": round(daily_npr_saved, 0),
            "co2_avoided_kg": round(daily_co2_kg_avoided, 1),
        },
        "annual": {
            "commuter_hours_saved": round(daily_commuter_hours_saved * 365, 0),
            "fuel_saved_liters": round(daily_fuel_saved_liters * 365, 0),
            "fuel_saved_npr": round(daily_npr_saved * 365, 0),
            "co2_avoided_kg": round(daily_co2_kg_avoided * 365, 0),
            "co2_avoided_tonnes": round((daily_co2_kg_avoided * 365) / 1000.0, 1),
        },
    }

    return {
        "available": True,
        "source": source,
        "is_24h": is_24h,
        "dataset_title": (
            "Kathmandu 24-Hour Sample (Koteshwor / Balkhu)"
            if source == "sample"
            else "Latest Processed CCTV Video Telemetry"
        ),
        "record_count": len(rows),
        "kpis": {
            "peak_window": peak_label,
            "peak_pcu_load": peak_pcu,
            "peak_speed_kmh": peak_speed,
            "motorbike_share_pct": motorbike_share_pct,
            "avg_speed_overall_kmh": round(
                sum(s for s in speed_series if s > 0) / max(1, sum(1 for s in speed_series if s > 0)),
                1,
            ),
            "congestion_windows": peak_windows[:6],
        },
        "time_series": {
            "labels": time_labels,
            "vehicles": volume_series,
            "pcu_load": pcu_series,
            "avg_speed_kmh": speed_series,
        },
        "speed_vs_density": speed_density_points,
        "class_breakdown": class_totals,
        "zones": zones_summary,
        "impact_projection": impact,
        "video_summary": _load_video_summary() if source == "video" else None,
    }


@app.get("/")
async def serve_index() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/api/health")
async def health_check() -> Dict[str, Any]:
    return {
        "status": "ok",
        "dependencies": {
            "cv2": _check_module_available("cv2"),
            "ultralytics": _check_module_available("ultralytics"),
            "deep_sort_realtime": _check_module_available("deep_sort_realtime"),
            "ffmpeg": bool(shutil.which("ffmpeg") or _check_module_available("imageio_ffmpeg")),
        },
        "sample_data_ready": DEFAULT_SAMPLE_CSV.exists(),
        "video_telemetry_ready": TELEMETRY_VIDEO_CSV.exists(),
        "latest_video_summary": _load_video_summary(),
    }


@app.get("/api/cv/config")
async def get_cv_config() -> Dict[str, Any]:
    return {
        "default_roi_zones": DEFAULT_ROI_ZONES_NORMALIZED,
        "pcu_weights": PCU_WEIGHTS,
        "default_meters_per_pixel": DEFAULT_METERS_PER_PIXEL,
        "adaptive_signal_defaults": ADAPTIVE_SIGNAL_DEFAULTS,
    }


@app.get("/api/cv/latest")
async def get_latest_cv_result() -> Dict[str, Any]:
    summary = _load_video_summary()
    if not summary:
        return {"available": False, "summary": None, "preview_rows": []}

    video_file = OUTPUTS_DIR / summary.get("output_video", "")
    preview_rows = _read_telemetry_rows(TELEMETRY_VIDEO_CSV)[:40]
    return {
        "available": video_file.exists(),
        "summary": summary,
        "preview_rows": preview_rows,
    }


def _run_cv_job(
    job_id: str,
    input_path: Path,
    output_path: Path,
    frame_skip: int,
    resize: str,
    meters_per_pixel: float,
    conf_threshold: float,
    model_name: str,
    roi_dict: Optional[Dict[str, List[List[float]]]],
) -> None:
    def _update_progress(current: int, total: int, message: str) -> None:
        pct = round(min(99.0, (current / max(total, 1)) * 100.0), 1)
        with _jobs_lock:
            if job_id in _cv_jobs:
                _cv_jobs[job_id].update(
                    {
                        "current_frame": current,
                        "total_frames": total,
                        "progress_pct": pct,
                        "message": message,
                    }
                )

    try:
        from cv_pipeline.process_video import process_traffic_video

        summary = process_traffic_video(
            input_video=input_path,
            output_video=output_path,
            telemetry_csv=TELEMETRY_VIDEO_CSV,
            summary_json=VIDEO_SUMMARY_JSON,
            model_name=model_name,
            conf_threshold=conf_threshold,
            frame_skip=frame_skip,
            resize=resize,
            meters_per_pixel=meters_per_pixel,
            roi_dict=roi_dict,
            progress_callback=_update_progress,
        )
        with _jobs_lock:
            _cv_jobs[job_id].update(
                {
                    "status": "completed",
                    "progress_pct": 100.0,
                    "message": "Video analysis complete",
                    "summary": summary,
                }
            )
    except Exception as exc:
        with _jobs_lock:
            _cv_jobs[job_id].update(
                {
                    "status": "failed",
                    "message": f"Processing failed: {exc}",
                    "error": str(exc),
                }
            )


@app.post("/api/cv/process")
async def process_uploaded_video(
    file: UploadFile = File(...),
    frame_skip: int = Form(2),
    resize: str = Form("960"),
    meters_per_pixel: float = Form(DEFAULT_METERS_PER_PIXEL),
    conf_threshold: float = Form(0.28),
    model_name: str = Form("yolo11n.pt"),
    roi_json: Optional[str] = Form(None),
) -> Dict[str, Any]:
    if not _check_module_available("cv2") or not _check_module_available("ultralytics"):
        raise HTTPException(
            status_code=503,
            detail="Missing CV packages. Run pip install -r requirements.txt first.",
        )

    filename = file.filename or "cctv_upload.mp4"
    suffix = Path(filename).suffix.lower() or ".mp4"
    if suffix not in (".mp4", ".mov", ".avi", ".mkv", ".webm"):
        raise HTTPException(status_code=400, detail="Unsupported video format. Upload .mp4, .mov, or .avi.")

    parsed_roi: Optional[Dict[str, List[List[float]]]] = None
    if roi_json and roi_json.strip():
        try:
            parsed_roi = json.loads(roi_json)
            if not isinstance(parsed_roi, dict):
                raise ValueError("ROI JSON must map zone names to polygon arrays.")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid ROI JSON: {exc}") from exc

    job_id = uuid.uuid4().hex[:10]
    safe_in = UPLOADS_DIR / f"upload_{job_id}{suffix}"
    safe_out = OUTPUTS_DIR / f"annotated_{job_id}.mp4"

    with safe_in.open("wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    with _jobs_lock:
        _cv_jobs[job_id] = {
            "job_id": job_id,
            "status": "running",
            "progress_pct": 1.0,
            "current_frame": 0,
            "total_frames": 0,
            "message": "Queued for YOLO + DeepSORT analysis...",
            "summary": None,
            "error": None,
        }

    worker = threading.Thread(
        target=_run_cv_job,
        args=(
            job_id,
            safe_in,
            safe_out,
            max(1, min(10, frame_skip)),
            resize,
            max(0.005, min(0.5, meters_per_pixel)),
            max(0.1, min(0.9, conf_threshold)),
            model_name,
            parsed_roi,
        ),
        daemon=True,
    )
    worker.start()

    return {"job_id": job_id, "status": "running"}


@app.get("/api/cv/status/{job_id}")
async def get_cv_job_status(job_id: str) -> Dict[str, Any]:
    with _jobs_lock:
        job = _cv_jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Processing job not found.")
        return dict(job)


@app.get("/api/telemetry")
async def get_telemetry_analytics(
    source: str = Query("sample", pattern="^(sample|video)$"),
) -> Dict[str, Any]:
    if source == "sample":
        if not DEFAULT_SAMPLE_CSV.exists():
            generate_kathmandu_24h_dataset(DEFAULT_SAMPLE_CSV)
        rows = _read_telemetry_rows(DEFAULT_SAMPLE_CSV)
    else:
        rows = _read_telemetry_rows(TELEMETRY_VIDEO_CSV)

    return _build_analytics_payload(rows, source=source)


@app.get("/api/telemetry/download")
async def download_telemetry_csv(
    source: str = Query("sample", pattern="^(sample|video)$"),
) -> FileResponse:
    path = DEFAULT_SAMPLE_CSV if source == "sample" else TELEMETRY_VIDEO_CSV
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"No CSV file found for source '{source}'.")
    download_name = "kathmandu_24h_sample_telemetry.csv" if source == "sample" else "cctv_video_telemetry.csv"
    return FileResponse(str(path), media_type="text/csv", filename=download_name)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)
