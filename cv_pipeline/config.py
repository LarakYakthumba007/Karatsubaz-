from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

COCO_VEHICLE_CLASSES: Dict[int, str] = {
    2: "car",
    3: "motorcycle",
    5: "bus",
    7: "truck",
}

COCO_BICYCLE_CLASS: Dict[int, str] = {
    1: "bicycle",
}

PCU_WEIGHTS: Dict[str, float] = {
    "motorcycle": 0.5,
    "bicycle": 0.5,
    "car": 1.0,
    "bus": 2.5,
    "truck": 2.5,
}

CLASS_COLORS_BGR: Dict[str, Tuple[int, int, int]] = {
    "motorcycle": (248, 198, 56),
    "bicycle": (235, 168, 192),
    "car": (129, 185, 16),
    "bus": (11, 158, 245),
    "truck": (68, 68, 239),
}

ZONE_COLORS_BGR: List[Tuple[int, int, int]] = [
    (248, 189, 56),
    (129, 185, 16),
    (11, 158, 245),
    (216, 114, 244),
]

DEFAULT_ROI_ZONES_NORMALIZED: Dict[str, List[List[float]]] = {
    "Approach A (North-South)": [
        [0.04, 0.28],
        [0.48, 0.28],
        [0.48, 0.96],
        [0.04, 0.96],
    ],
    "Approach B (East-West)": [
        [0.52, 0.28],
        [0.96, 0.28],
        [0.96, 0.96],
        [0.52, 0.96],
    ],
}

DEFAULT_METERS_PER_PIXEL: float = 0.055

SPEED_CONFIG: Dict[str, Any] = {
    "window_frames": 8,
    "ema_alpha": 0.30,
    "min_speed_kmh": 0.0,
    "max_speed_kmh": 100.0,
    "min_displacement_m": 0.12,
}

ADAPTIVE_SIGNAL_DEFAULTS: Dict[str, float] = {
    "t_min_sec": 10.0,
    "t_max_sec": 60.0,
    "k_pcu": 1.8,
    "yellow_sec": 3.0,
    "fixed_green_sec": 30.0,
}

NEPAL_IMPACT_CONSTANTS: Dict[str, Any] = {
    "idle_fuel_l_per_hr": {
        "motorcycle": 0.18,
        "bicycle": 0.0,
        "car": 0.70,
        "bus": 1.50,
        "truck": 1.50,
    },
    "fuel_price_npr_per_liter": 170.0,
    "co2_kg_per_liter": 2.31,
    "avg_passengers_per_vehicle": {
        "motorcycle": 1.3,
        "car": 2.1,
        "bus": 26.0,
        "truck": 1.5,
    },
    "adaptive_wait_reduction_ratio": 0.34,
    "avg_fixed_wait_sec_baseline": 44.0,
}


def compute_pcu_load(
    motorcycles: int = 0,
    cars: int = 0,
    buses: int = 0,
    trucks: int = 0,
    bicycles: int = 0,
) -> float:
    load = (
        motorcycles * PCU_WEIGHTS["motorcycle"]
        + bicycles * PCU_WEIGHTS["bicycle"]
        + cars * PCU_WEIGHTS["car"]
        + buses * PCU_WEIGHTS["bus"]
        + trucks * PCU_WEIGHTS["truck"]
    )
    return round(float(load), 2)


def compute_adaptive_green_time(
    pcu_load: float,
    t_min: float = ADAPTIVE_SIGNAL_DEFAULTS["t_min_sec"],
    t_max: float = ADAPTIVE_SIGNAL_DEFAULTS["t_max_sec"],
    k_pcu: float = ADAPTIVE_SIGNAL_DEFAULTS["k_pcu"],
) -> float:
    raw = t_min + k_pcu * max(0.0, float(pcu_load))
    return round(float(np.clip(raw, t_min, t_max)), 1)


def load_roi_zones(
    roi_config_path: Optional[str] = None,
    roi_dict: Optional[Dict[str, List[List[float]]]] = None,
) -> Dict[str, List[List[float]]]:
    if roi_dict is not None:
        return roi_dict
    if roi_config_path:
        path = Path(roi_config_path)
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict) or not data:
            raise ValueError("ROI config JSON must be a non-empty object mapping zone names to polygons.")
        return data
    return DEFAULT_ROI_ZONES_NORMALIZED


def scale_roi_polygons(
    zones: Dict[str, Sequence[Sequence[float]]],
    frame_width: int,
    frame_height: int,
) -> Dict[str, np.ndarray]:
    scaled: Dict[str, np.ndarray] = {}
    for name, points in zones.items():
        pts_arr = np.array(points, dtype=np.float32)
        if pts_arr.ndim != 2 or pts_arr.shape[1] != 2 or len(pts_arr) < 3:
            raise ValueError(f"ROI zone '{name}' must have at least 3 [x, y] vertices.")
        if float(np.max(pts_arr)) <= 1.001 and float(np.min(pts_arr)) >= 0.0:
            pts_arr[:, 0] *= frame_width
            pts_arr[:, 1] *= frame_height
        scaled[name] = np.round(pts_arr).astype(np.int32)
    return scaled
