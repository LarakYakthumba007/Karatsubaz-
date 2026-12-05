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
from fastapi.responses import FileResponse, Response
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

    asymmetry_samples: List[float] = []
    zone_names_list = list(zone_agg.keys())
    if len(zone_names_list) >= 2:
        by_ts_zone: Dict[int, Dict[str, float]] = defaultdict(dict)
        for r in rows:
            by_ts_zone[r["timestamp_sec"]][r["zone"]] = r["pcu_load"]
        for zmap in by_ts_zone.values():
            vals = list(zmap.values())
            if len(vals) >= 2 and sum(vals) > 0:
                asymmetry_samples.append(abs(vals[0] - vals[1]) / sum(vals))

    avg_asymmetry = (sum(asymmetry_samples) / len(asymmetry_samples)) if asymmetry_samples else 0.25
    congestion_factor = min(1.0, peak_pcu / 80.0) if peak_pcu > 0 else 0.45

    wait_reduction_pct = round(min(46.0, max(24.0, 22.0 + avg_asymmetry * 34.0 + congestion_factor * 11.0)), 1)
    co2_reduction_pct = round(max(20.0, wait_reduction_pct * 0.91), 1)
    fuel_reduction_pct = co2_reduction_pct
    throughput_gain_pct = round(min(30.0, max(12.0, wait_reduction_pct * 0.58)), 1)

    baseline_wait_sec = NEPAL_IMPACT_CONSTANTS["avg_fixed_wait_sec_baseline"]
    adaptive_wait_sec = round(baseline_wait_sec * (1.0 - wait_reduction_pct / 100.0), 1)
    wait_saved_per_veh_sec = baseline_wait_sec - adaptive_wait_sec

    idle_rates = NEPAL_IMPACT_CONSTANTS["idle_fuel_l_per_hr"]
    pax_map = NEPAL_IMPACT_CONSTANTS["avg_passengers_per_vehicle"]

    daily_fixed_fuel_liters = 0.0
    daily_fuel_saved_liters = 0.0
    daily_commuter_hours_saved = 0.0
    for cls_key, count in daily_by_class.items():
        fixed_idle_hrs = (count * baseline_wait_sec) / 3600.0
        saved_idle_hrs = (count * wait_saved_per_veh_sec) / 3600.0
        daily_fixed_fuel_liters += fixed_idle_hrs * idle_rates[cls_key]
        daily_fuel_saved_liters += saved_idle_hrs * idle_rates[cls_key]
        daily_commuter_hours_saved += saved_idle_hrs * pax_map[cls_key]

    fuel_price = NEPAL_IMPACT_CONSTANTS["fuel_price_npr_per_liter"]
    co2_per_l = NEPAL_IMPACT_CONSTANTS["co2_kg_per_liter"]

    daily_npr_saved = daily_fuel_saved_liters * fuel_price
    daily_co2_kg_avoided = daily_fuel_saved_liters * co2_per_l
    daily_fixed_co2_kg = daily_fixed_fuel_liters * co2_per_l
    daily_adaptive_co2_kg = max(0.0, daily_fixed_co2_kg - daily_co2_kg_avoided)
    daily_fixed_npr = daily_fixed_fuel_liters * fuel_price
    daily_adaptive_npr = max(0.0, daily_fixed_npr - daily_npr_saved)

    pcu_by_class = {
        "motorcycles": round(class_totals["motorcycles"] * PCU_WEIGHTS["motorcycle"], 1),
        "cars": round(class_totals["cars"] * PCU_WEIGHTS["car"], 1),
        "buses": round(class_totals["buses"] * PCU_WEIGHTS["bus"], 1),
        "trucks": round(class_totals["trucks"] * PCU_WEIGHTS["truck"], 1),
    }

    time_of_day_schedule: List[Dict[str, Any]] = []
    if is_24h:
        periods = [
            ("Morning Rush", "09:00 - 11:00", range(9, 11), 54.0),
            ("Midday Flow", "11:00 - 16:00", range(11, 16), 36.0),
            ("Evening Peak", "16:00 - 19:00", range(16, 19), 58.0),
            ("Off-Peak / Night", "20:00 - 06:00", list(range(20, 24)) + list(range(0, 6)), 24.0),
        ]
        for p_name, p_hours, hr_set, base_wait in periods:
            z_pcus: Dict[str, List[float]] = defaultdict(list)
            p_speeds: List[float] = []
            for r in rows:
                hr = (r["timestamp_sec"] // 3600) % 24
                if hr in hr_set:
                    z_pcus[r["zone"]].append(r["pcu_load"])
                    if r["avg_speed_kmh"] > 0:
                        p_speeds.append(r["avg_speed_kmh"])
            greens = {}
            mean_z = []
            for zn in zone_names_list:
                avg_zp = (sum(z_pcus[zn]) / len(z_pcus[zn])) if z_pcus[zn] else 0.0
                mean_z.append(avg_zp)
                greens[zn] = compute_adaptive_green_time(avg_zp)
            p_asym = (
                abs(mean_z[0] - mean_z[1]) / max(1.0, sum(mean_z))
                if len(mean_z) >= 2
                else avg_asymmetry
            )
            p_red = round(min(48.0, max(24.0, wait_reduction_pct * 0.85 + p_asym * 28.0)), 1)
            smart_wait = round(base_wait * (1.0 - p_red / 100.0), 1)
            time_of_day_schedule.append(
                {
                    "period": p_name,
                    "hours": p_hours,
                    "avg_speed_kmh": round(sum(p_speeds) / len(p_speeds), 1) if p_speeds else 0.0,
                    "fixed_wait_sec": base_wait,
                    "adaptive_wait_sec": smart_wait,
                    "wait_reduction_pct": p_red,
                    "green_splits": greens,
                }
            )
    else:
        time_of_day_schedule.append(
            {
                "period": "Observed CCTV Clip",
                "hours": f"00:00 - {_format_sec_label(max_ts)}",
                "avg_speed_kmh": round(
                    sum(s for s in speed_series if s > 0) / max(1, sum(1 for s in speed_series if s > 0)),
                    1,
                ),
                "fixed_wait_sec": baseline_wait_sec,
                "adaptive_wait_sec": adaptive_wait_sec,
                "wait_reduction_pct": wait_reduction_pct,
                "green_splits": {z["zone"]: z["recommended_green_sec"] for z in zones_summary},
            }
        )

    bus_share_pct = round(((class_totals["buses"] + class_totals["trucks"]) / total_all_veh) * 100.0, 1)
    total_pcu_sum = sum(pcu_by_class.values()) or 1.0
    heavy_pcu_share_pct = round(((pcu_by_class["buses"] + pcu_by_class["trucks"]) / total_pcu_sum) * 100.0, 1)
    bus_pax_daily = int(round(daily_by_class["bus"] * pax_map["bus"]))
    car_pax_daily = int(round(daily_by_class["car"] * pax_map["car"]))

    projected_peak_speed = round(min(42.0, peak_speed * (1.0 + throughput_gain_pct / 100.0 * 1.45)), 1)
    annual_co2_kg = daily_co2_kg_avoided * 365
    trees_equivalent_per_chowk = int(round(annual_co2_kg / 21.0))
    work_years_saved_per_chowk = round((daily_commuter_hours_saved * 365) / 2000.0, 1)
    sensor_capex_avoided_npr_per_chowk = 5500000

    current_vs_retrofit = [
        {
            "metric": "Average Wait per Vehicle",
            "current": f"{baseline_wait_sec:.1f} s",
            "retrofit": f"{adaptive_wait_sec:.1f} s",
            "delta": f"-{wait_reduction_pct}%",
        },
        {
            "metric": "Peak-Hour Corridor Speed",
            "current": f"{peak_speed:.1f} km/h",
            "retrofit": f"{projected_peak_speed:.1f} km/h",
            "delta": f"+{round(((projected_peak_speed - peak_speed) / max(1.0, peak_speed)) * 100.0, 0):.0f}%",
        },
        {
            "metric": "Daily Idle CO₂ (per Chowk)",
            "current": f"{round(daily_fixed_co2_kg, 0):.0f} kg",
            "retrofit": f"{round(daily_adaptive_co2_kg, 0):.0f} kg",
            "delta": f"-{co2_reduction_pct}%",
        },
        {
            "metric": "Daily Wasted Fuel Cost (per Chowk)",
            "current": f"NPR {int(round(daily_fixed_npr)):,}",
            "retrofit": f"NPR {int(round(daily_adaptive_npr)):,}",
            "delta": f"-{fuel_reduction_pct}%",
        },
        {
            "metric": "Ambulance Intersection Clearance",
            "current": "Up to 33s red lock",
            "retrofit": "< 6s green corridor",
            "delta": "~80% faster",
        },
        {
            "metric": "Road Sensor Hardware & Digging",
            "current": "NPR 55L+ / chowk",
            "retrofit": "NPR 0 (existing CCTV)",
            "delta": "Zero digging",
        },
    ]

    rollout_roadmap = [
        {
            "phase": "Phase 1 · Weeks 1–4",
            "title": "3-Chowk Pilot Retrofit",
            "sites": "Koteshwor, Balkhu, Kalanki",
            "deliverable": "Tap existing Traffic Police CCTV RTSP feeds, run edge YOLO+DeepSORT, validate wait & queue drops in shadow mode before enabling live relay control.",
        },
        {
            "phase": "Phase 2 · Months 2–4",
            "title": "20-Chowk Ring Road Corridor",
            "sites": "Full Ring Road + Maitighar–Baneshwor",
            "deliverable": "Sync adjacent adaptive controllers for green-wave progression, enable ambulance pre-emption, and publish live congestion APIs for Kathmandu Metropolitan City.",
        },
        {
            "phase": "Phase 3 · Months 5–12",
            "title": "50+ National Urban Network",
            "sites": "Kathmandu, Lalitpur, Pokhara, Biratnagar",
            "deliverable": "Central urban mobility analytics warehouse powering public bus priority, air-quality reporting, and evidence-based road investment planning.",
        },
    ]

    data_actions = [
        {
            "category": "Adaptive Signal Control",
            "title": "Replace Static 30s Timers with PCU-Weighted Splits",
            "metric": f"-{wait_reduction_pct}% Avg Wait",
            "detail": (
                f"Average wait drops from {baseline_wait_sec:.0f}s to {adaptive_wait_sec:.1f}s per vehicle "
                f"by shifting green time toward the heavier approach (peak {peak_pcu} PCU at {peak_label}) "
                f"and ending empty-road green phases early after 10s."
            ),
        },
        {
            "category": "Emissions & Fuel Import Bill",
            "title": "Cut Tailpipe CO₂ & Nepal Petroleum Import Drain",
            "metric": f"-{co2_reduction_pct}% Idle CO₂",
            "detail": (
                f"Because Nepal imports 100% of petrol and diesel, cutting idle burn avoids "
                f"{round(daily_co2_kg_avoided, 1)} kg CO₂/day ({round(annual_co2_kg / 1000.0, 1)} t/yr, "
                f"equal to {trees_equivalent_per_chowk:,} mature trees) and saves NPR {int(round(daily_npr_saved)):,}/day per chowk."
            ),
        },
        {
            "category": "Two-Wheeler & Transit Equity",
            "title": "Prioritize High-Occupancy Buses & Paint Bike Boxes",
            "metric": f"{motorbike_share_pct}% Bikes · {heavy_pcu_share_pct}% Heavy PCU",
            "detail": (
                f"Two-wheelers represent {motorbike_share_pct}% of vehicles (justifying painted front waiting boxes), "
                f"while buses & trucks are {bus_share_pct}% of vehicles yet {heavy_pcu_share_pct}% of road PCU load. "
                f"Buses move ~{bus_pax_daily:,} commuters/day vs. ~{car_pax_daily:,} in cars."
            ),
        },
        {
            "category": "Corridor & Enforcement Ops",
            "title": "Target Peak Hours for Green-Wave & Freight Rules",
            "metric": f"Speed drops to {peak_speed} km/h",
            "detail": (
                f"Peak congestion windows ({', '.join(peak_windows[:4]) or peak_label}) show severe speed collapse. "
                f"Telemetry pinpoints exact hours for inter-chowk green waves, traffic police shift scheduling, "
                f"and daytime heavy-truck entry restrictions."
            ),
        },
    ]

    impact = {
        "estimated_daily_vehicles": daily_total_vehicles,
        "avg_wait_saved_sec_per_vehicle": round(wait_saved_per_veh_sec, 1),
        "baseline_wait_sec": baseline_wait_sec,
        "adaptive_wait_sec": adaptive_wait_sec,
        "percentages": {
            "wait_time_reduction_pct": wait_reduction_pct,
            "co2_reduction_pct": co2_reduction_pct,
            "fuel_reduction_pct": fuel_reduction_pct,
            "throughput_gain_pct": throughput_gain_pct,
        },
        "daily": {
            "commuter_hours_saved": round(daily_commuter_hours_saved, 1),
            "fuel_saved_liters": round(daily_fuel_saved_liters, 1),
            "fuel_saved_npr": round(daily_npr_saved, 0),
            "co2_avoided_kg": round(daily_co2_kg_avoided, 1),
            "baseline_co2_kg": round(daily_fixed_co2_kg, 1),
        },
        "annual": {
            "commuter_hours_saved": round(daily_commuter_hours_saved * 365, 0),
            "work_years_reclaimed": work_years_saved_per_chowk,
            "fuel_saved_liters": round(daily_fuel_saved_liters * 365, 0),
            "fuel_saved_npr": round(daily_npr_saved * 365, 0),
            "co2_avoided_kg": round(annual_co2_kg, 0),
            "co2_avoided_tonnes": round(annual_co2_kg / 1000.0, 1),
            "trees_equivalent": trees_equivalent_per_chowk,
            "sensor_capex_avoided_npr": sensor_capex_avoided_npr_per_chowk,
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
            "heavy_pcu_share_pct": heavy_pcu_share_pct,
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
        "pcu_breakdown": pcu_by_class,
        "zones": zones_summary,
        "impact_projection": impact,
        "current_vs_retrofit": current_vs_retrofit,
        "time_of_day_schedule": time_of_day_schedule,
        "data_actions": data_actions,
        "rollout_roadmap": rollout_roadmap,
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


@app.get("/api/cv/uploads")
async def list_uploaded_videos() -> Dict[str, Any]:
    allowed = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
    files = []
    if UPLOADS_DIR.exists():
        for p in sorted(UPLOADS_DIR.iterdir()):
            if p.is_file() and p.suffix.lower() in allowed:
                files.append(
                    {
                        "name": p.name,
                        "size_mb": round(p.stat().st_size / 1e6, 2),
                    }
                )
    return {"files": files}


@app.get("/api/cv/first-frame/{filename}")
async def get_uploaded_first_frame(
    filename: str,
    resize: str = Query("960"),
) -> Response:
    safe_name = Path(filename).name
    target = UPLOADS_DIR / safe_name
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Uploaded video not found.")
    from cv_pipeline.process_video import extract_first_frame_jpeg

    jpeg_bytes, width, height = extract_first_frame_jpeg(target, resize=resize)
    return Response(
        content=jpeg_bytes,
        media_type="image/jpeg",
        headers={"X-Frame-Width": str(width), "X-Frame-Height": str(height)},
    )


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
    roi_only: bool,
    homography_dims: Optional[str],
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
            roi_only=roi_only,
            homography_dims=homography_dims,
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
    file: Optional[UploadFile] = File(None),
    existing_filename: Optional[str] = Form(None),
    frame_skip: int = Form(1),
    resize: str = Form("960"),
    meters_per_pixel: float = Form(DEFAULT_METERS_PER_PIXEL),
    conf_threshold: float = Form(0.35),
    model_name: str = Form("yolo11s.pt"),
    roi_json: Optional[str] = Form(None),
    roi_only: bool = Form(True),
    homography_dims: Optional[str] = Form(None),
) -> Dict[str, Any]:
    if not _check_module_available("cv2") or not _check_module_available("ultralytics"):
        raise HTTPException(
            status_code=503,
            detail="Missing CV packages. Run pip install -r requirements.txt first.",
        )

    parsed_roi: Optional[Dict[str, List[List[float]]]] = None
    if roi_json and roi_json.strip():
        try:
            parsed_roi = json.loads(roi_json)
            if not isinstance(parsed_roi, dict) or not parsed_roi:
                raise ValueError("ROI JSON must map at least one zone name to 4 polygon points.")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid ROI JSON: {exc}") from exc

    job_id = uuid.uuid4().hex[:10]

    if existing_filename and existing_filename.strip():
        safe_name = Path(existing_filename.strip()).name
        safe_in = UPLOADS_DIR / safe_name
        if not safe_in.exists():
            raise HTTPException(status_code=404, detail=f"Video '{safe_name}' not found in uploads/.")
        safe_out = OUTPUTS_DIR / f"{safe_in.stem}_annotated_{job_id}.mp4"
    elif file is not None:
        filename = file.filename or "cctv_upload.mp4"
        suffix = Path(filename).suffix.lower() or ".mp4"
        if suffix not in (".mp4", ".mov", ".avi", ".mkv", ".webm"):
            raise HTTPException(status_code=400, detail="Unsupported video format. Upload .mp4, .mov, or .avi.")
        safe_in = UPLOADS_DIR / f"upload_{job_id}{suffix}"
        safe_out = OUTPUTS_DIR / f"annotated_{job_id}.mp4"
        with safe_in.open("wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
    else:
        raise HTTPException(status_code=400, detail="Select a video from uploads or upload a new file.")

    clean_dims = homography_dims.strip() if homography_dims and homography_dims.strip() else None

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
            bool(roi_only),
            clean_dims,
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
