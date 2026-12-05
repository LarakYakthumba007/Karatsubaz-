from __future__ import annotations

import argparse
import csv
import json
import math
import shutil
import subprocess
import sys
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cv_pipeline.config import (
    CLASS_COLORS_BGR,
    COCO_BICYCLE_CLASS,
    COCO_VEHICLE_CLASSES,
    DEFAULT_METERS_PER_PIXEL,
    PCU_WEIGHTS,
    SPEED_CONFIG,
    ZONE_COLORS_BGR,
    compute_adaptive_green_time,
    compute_pcu_load,
    load_roi_zones,
    scale_roi_polygons,
)


class SpeedEstimator:
    def __init__(
        self,
        source_fps: float,
        meters_per_pixel: float = DEFAULT_METERS_PER_PIXEL,
        homography_matrix: Optional[np.ndarray] = None,
        window_frames: int = SPEED_CONFIG["window_frames"],
        ema_alpha: float = SPEED_CONFIG["ema_alpha"],
        min_speed_kmh: float = SPEED_CONFIG["min_speed_kmh"],
        max_speed_kmh: float = SPEED_CONFIG["max_speed_kmh"],
        min_displacement_m: float = SPEED_CONFIG["min_displacement_m"],
    ) -> None:
        self.source_fps = max(1.0, float(source_fps))
        self.meters_per_pixel = float(meters_per_pixel)
        self.homography_matrix = homography_matrix
        self.window_frames = max(2, int(window_frames))
        self.ema_alpha = float(ema_alpha)
        self.min_speed_kmh = float(min_speed_kmh)
        self.max_speed_kmh = float(max_speed_kmh)
        self.min_displacement_m = float(min_displacement_m)
        self._history: Dict[str, Deque[Tuple[int, float, float]]] = {}
        self._ema_speeds: Dict[str, float] = {}

    def _pixel_to_meters(self, px: float, py: float) -> Tuple[float, float]:
        if self.homography_matrix is not None:
            pt = np.array([[[px, py]]], dtype=np.float32)
            projected = cv2.perspectiveTransform(pt, self.homography_matrix)
            return float(projected[0, 0, 0]), float(projected[0, 0, 1])
        return px * self.meters_per_pixel, py * self.meters_per_pixel

    def update(self, track_id: str, frame_idx: int, px: float, py: float) -> float:
        mx, my = self._pixel_to_meters(px, py)
        history = self._history.get(track_id)
        if history is None:
            history = deque(maxlen=self.window_frames)
            self._history[track_id] = history
        history.append((frame_idx, mx, my))

        if len(history) < 2:
            self._ema_speeds.setdefault(track_id, 0.0)
            return self._ema_speeds[track_id]

        old_frame, old_x, old_y = history[0]
        dt_sec = (frame_idx - old_frame) / self.source_fps
        if dt_sec <= 1e-4:
            return self._ema_speeds.get(track_id, 0.0)

        dist_m = math.hypot(mx - old_x, my - old_y)
        if dist_m < self.min_displacement_m:
            raw_speed_kmh = 0.0
        else:
            raw_speed_kmh = (dist_m / dt_sec) * 3.6

        raw_speed_kmh = max(self.min_speed_kmh, min(self.max_speed_kmh, raw_speed_kmh))

        prev_ema = self._ema_speeds.get(track_id)
        if prev_ema is None or (prev_ema == 0.0 and len(history) == 2):
            smoothed = raw_speed_kmh
        else:
            smoothed = self.ema_alpha * raw_speed_kmh + (1.0 - self.ema_alpha) * prev_ema

        smoothed = max(self.min_speed_kmh, min(self.max_speed_kmh, smoothed))
        self._ema_speeds[track_id] = smoothed
        return smoothed

    def prune_stale(self, active_ids: set[str], max_stored: int = 1500) -> None:
        if len(self._history) <= max_stored:
            return
        stale = [tid for tid in self._history if tid not in active_ids]
        for tid in stale[: len(stale) // 2]:
            self._history.pop(tid, None)
            self._ema_speeds.pop(tid, None)


class TrackClassStabilizer:
    def __init__(self, lock_after_frames: int = 12) -> None:
        self.lock_after_frames = lock_after_frames
        self._votes: Dict[str, Dict[str, float]] = {}
        self._counts: Dict[str, int] = {}
        self._locked: Dict[str, str] = {}

    def update(self, track_id: str, det_class: str, det_conf: float) -> str:
        if track_id in self._locked:
            return self._locked[track_id]

        weight = max(0.1, float(det_conf))
        votes = self._votes.setdefault(track_id, {})
        votes[det_class] = votes.get(det_class, 0.0) + weight
        self._counts[track_id] = self._counts.get(track_id, 0) + 1

        best_class = max(votes.items(), key=lambda kv: kv[1])[0]
        if self._counts[track_id] >= self.lock_after_frames:
            self._locked[track_id] = best_class
        return best_class


class SignalTimingSmoother:
    def __init__(self, update_interval_sec: float = 3.0, window_sec: float = 3.0, fps: float = 25.0) -> None:
        self.update_interval_sec = max(1.0, float(update_interval_sec))
        maxlen = max(5, int(round(window_sec * max(1.0, fps))))
        self._pcu_window: Deque[float] = deque(maxlen=maxlen)
        self._last_update_ts: float = -1e9
        self._displayed_green: float = compute_adaptive_green_time(0.0)
        self._smoothed_pcu: float = 0.0

    def update(self, timestamp_sec: float, instant_pcu: float) -> Tuple[float, float]:
        self._pcu_window.append(float(instant_pcu))
        self._smoothed_pcu = float(np.mean(self._pcu_window))
        if timestamp_sec - self._last_update_ts >= self.update_interval_sec:
            target_green = compute_adaptive_green_time(self._smoothed_pcu)
            if self._last_update_ts < 0:
                self._displayed_green = target_green
            else:
                self._displayed_green = round(0.6 * target_green + 0.4 * self._displayed_green, 1)
            self._last_update_ts = timestamp_sec
        return self._smoothed_pcu, self._displayed_green


def parse_resize_arg(
    resize_spec: Optional[str],
    orig_width: int,
    orig_height: int,
) -> Tuple[int, int]:
    if not resize_spec:
        w, h = orig_width, orig_height
    else:
        spec = str(resize_spec).strip().lower()
        if spec in ("0", "none", "orig", "original"):
            w, h = orig_width, orig_height
        elif "x" in spec:
            parts = spec.split("x", 1)
            w, h = int(parts[0]), int(parts[1])
        else:
            target_w = int(spec)
            if target_w <= 0 or target_w >= orig_width:
                w, h = orig_width, orig_height
            else:
                scale = target_w / float(orig_width)
                w = target_w
                h = int(round(orig_height * scale))

    w = max(2, w - (w % 2))
    h = max(2, h - (h % 2))
    return w, h


def extract_first_frame_jpeg(
    video_path: str | Path,
    resize: Optional[str] = "960",
) -> Tuple[bytes, int, int]:
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Could not open video: {video_path}")
    ok, frame = cap.read()
    orig_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    orig_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.release()
    if not ok or frame is None:
        raise RuntimeError(f"Could not read first frame from: {video_path}")

    out_w, out_h = parse_resize_arg(resize, orig_w, orig_h)
    if (frame.shape[1], frame.shape[0]) != (out_w, out_h):
        frame = cv2.resize(frame, (out_w, out_h), interpolation=cv2.INTER_AREA)

    ok_enc, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
    if not ok_enc:
        raise RuntimeError("Failed to encode first frame as JPEG.")
    return bytes(buf), out_w, out_h


def select_roi_interactive(
    video_path: str | Path,
    resize: Optional[str] = "960",
    save_json_path: Optional[str | Path] = None,
) -> Dict[str, List[List[float]]]:
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV could not open video: {video_path}")
    ok, first_frame = cap.read()
    orig_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    orig_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.release()
    if not ok or first_frame is None:
        raise RuntimeError(f"Could not read first frame from: {video_path}")

    out_w, out_h = parse_resize_arg(resize, orig_w, orig_h)
    if (first_frame.shape[1], first_frame.shape[0]) != (out_w, out_h):
        base_frame = cv2.resize(first_frame, (out_w, out_h), interpolation=cv2.INTER_AREA)
    else:
        base_frame = first_frame.copy()

    completed_zones: List[Tuple[str, List[Tuple[int, int]]]] = []
    current_points: List[Tuple[int, int]] = []
    window_name = "Select 4 Points (1+ Approaches) - ENTER to Run, ESC to Cancel"

    def _on_mouse(event: int, x: int, y: int, _flags: int, _param: Any) -> None:
        if event == cv2.EVENT_LBUTTONDOWN:
            if len(current_points) < 4:
                current_points.append((int(x), int(y)))
        elif event == cv2.EVENT_RBUTTONDOWN:
            if current_points:
                current_points.pop()

    cv2.namedWindow(window_name, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(window_name, min(1280, out_w), min(760, out_h))
    cv2.setMouseCallback(window_name, _on_mouse)

    try:
        while True:
            canvas = base_frame.copy()
            overlay = canvas.copy()

            for idx, (z_name, pts) in enumerate(completed_zones):
                color = ZONE_COLORS_BGR[idx % len(ZONE_COLORS_BGR)]
                poly = np.array(pts, dtype=np.int32)
                cv2.fillPoly(overlay, [poly], color)

            active_idx = len(completed_zones)
            active_color = ZONE_COLORS_BGR[active_idx % len(ZONE_COLORS_BGR)]
            if len(current_points) == 4:
                cv2.fillPoly(overlay, [np.array(current_points, dtype=np.int32)], active_color)

            cv2.addWeighted(overlay, 0.24, canvas, 0.76, 0, canvas)

            for idx, (z_name, pts) in enumerate(completed_zones):
                color = ZONE_COLORS_BGR[idx % len(ZONE_COLORS_BGR)]
                poly = np.array(pts, dtype=np.int32)
                cv2.polylines(canvas, [poly], True, color, 2, cv2.LINE_AA)
                for p_idx, (px, py) in enumerate(pts, 1):
                    cv2.circle(canvas, (px, py), 5, color, -1, cv2.LINE_AA)
                    cv2.putText(canvas, str(p_idx), (px + 7, py - 5), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 2, cv2.LINE_AA)
                lx = int(np.min(poly[:, 0])) + 8
                ly = max(72, int(np.min(poly[:, 1])) + 22)
                cv2.putText(canvas, z_name, (lx, ly), cv2.FONT_HERSHEY_SIMPLEX, 0.58, color, 2, cv2.LINE_AA)

            if current_points:
                pts_arr = np.array(current_points, dtype=np.int32)
                is_closed = len(current_points) == 4
                cv2.polylines(canvas, [pts_arr], is_closed, active_color, 2, cv2.LINE_AA)
                for p_idx, (px, py) in enumerate(current_points, 1):
                    cv2.circle(canvas, (px, py), 6, active_color, -1, cv2.LINE_AA)
                    cv2.circle(canvas, (px, py), 8, (255, 255, 255), 1, cv2.LINE_AA)
                    cv2.putText(canvas, str(p_idx), (px + 9, py - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2, cv2.LINE_AA)

            bar = canvas.copy()
            cv2.rectangle(bar, (0, 0), (out_w, 56), (10, 16, 30), -1)
            cv2.addWeighted(bar, 0.85, canvas, 0.15, 0, canvas)
            zone_label = f"Approach {active_idx + 1}"
            status = f"{zone_label}: {len(current_points)}/4 pts  |  Saved zones: {len(completed_zones)}"
            cv2.putText(canvas, status, (12, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.54, (56, 189, 248), 2, cv2.LINE_AA)
            hint = "Left-Click: Point | Right-Click/Z: Undo | R: Clear | N: Add 2nd Way | ENTER: Start | ESC: Cancel"
            cv2.putText(canvas, hint, (12, 44), cv2.FONT_HERSHEY_SIMPLEX, 0.44, (226, 232, 240), 1, cv2.LINE_AA)

            cv2.imshow(window_name, canvas)
            key = cv2.waitKey(20) & 0xFF

            if key in (27, ord("q"), ord("Q")):
                raise KeyboardInterrupt("ROI selection cancelled.")
            if key in (ord("z"), ord("Z")):
                if current_points:
                    current_points.pop()
            elif key in (ord("r"), ord("R")):
                current_points.clear()
            elif key in (ord("n"), ord("N")):
                if len(current_points) == 4:
                    completed_zones.append((f"Approach {len(completed_zones) + 1}", list(current_points)))
                    current_points.clear()
            elif key in (13, 10, 32):
                if len(current_points) == 4:
                    completed_zones.append((f"Approach {len(completed_zones) + 1}", list(current_points)))
                    current_points.clear()
                if completed_zones:
                    break
    finally:
        cv2.destroyWindow(window_name)

    roi_normalized: Dict[str, List[List[float]]] = {}
    for z_name, pts in completed_zones:
        roi_normalized[z_name] = [
            [round(px / float(out_w), 4), round(py / float(out_h), 4)] for px, py in pts
        ]

    if save_json_path:
        save_path = Path(save_json_path)
        save_path.parent.mkdir(parents=True, exist_ok=True)
        with save_path.open("w", encoding="utf-8") as fh:
            json.dump(roi_normalized, fh, indent=2)

    return roi_normalized


def load_homography_matrix(
    homography_json_path: Optional[str],
    frame_width: int,
    frame_height: int,
) -> Optional[np.ndarray]:
    if not homography_json_path:
        return None
    with Path(homography_json_path).open("r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    src = np.array(cfg["src_points"], dtype=np.float32)
    dst = np.array(cfg["dst_meters"], dtype=np.float32)
    if src.shape != (4, 2) or dst.shape != (4, 2):
        raise ValueError("Homography config requires 4x2 'src_points' and 4x2 'dst_meters'.")
    if float(np.max(src)) <= 1.001 and float(np.min(src)) >= 0.0:
        src[:, 0] *= frame_width
        src[:, 1] *= frame_height
    return cv2.getPerspectiveTransform(src, dst)


def build_homography_from_roi(
    roi_polygons: Dict[str, np.ndarray],
    dims_spec: Optional[str],
) -> Optional[np.ndarray]:
    if not dims_spec or not roi_polygons:
        return None
    parts = dims_spec.lower().split("x", 1)
    if len(parts) != 2:
        raise ValueError("homography_dims must be formatted as WIDTHxLENGTH in meters, e.g. 7x25")
    width_m = float(parts[0])
    length_m = float(parts[1])
    first_poly = next(iter(roi_polygons.values()))
    if len(first_poly) != 4:
        return None
    src = first_poly.astype(np.float32)
    dst = np.array(
        [[0.0, 0.0], [width_m, 0.0], [width_m, length_m], [0.0, length_m]],
        dtype=np.float32,
    )
    return cv2.getPerspectiveTransform(src, dst)


def _find_ffmpeg_executable() -> Optional[str]:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def _open_video_writer(
    output_path: Path,
    fps: float,
    frame_size: Tuple[int, int],
) -> Tuple[cv2.VideoWriter, str]:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    for codec in ("avc1", "H264", "mp4v"):
        fourcc = cv2.VideoWriter_fourcc(*codec)
        writer = cv2.VideoWriter(str(output_path), fourcc, fps, frame_size)
        if writer.isOpened():
            return writer, codec
        writer.release()
    raise RuntimeError(f"Failed to initialize OpenCV VideoWriter for {output_path}")


def _transcode_for_browser_if_needed(video_path: Path, used_codec: str) -> Tuple[str, bool]:
    if used_codec.lower() in ("avc1", "h264"):
        return used_codec, True

    ffmpeg_exe = _find_ffmpeg_executable()
    if not ffmpeg_exe:
        return used_codec, False

    temp_out = video_path.with_name(f"{video_path.stem}_h264_tmp{video_path.suffix}")
    cmd = [
        ffmpeg_exe,
        "-y",
        "-i",
        str(video_path),
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "23",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        "-an",
        str(temp_out),
    ]
    try:
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=300,
        )
        if result.returncode == 0 and temp_out.exists() and temp_out.stat().st_size > 0:
            temp_out.replace(video_path)
            return "h264 (ffmpeg)", True
    except Exception:
        pass
    finally:
        if temp_out.exists():
            temp_out.unlink(missing_ok=True)
    return used_codec, False


def _draw_overlays(
    frame: np.ndarray,
    roi_polygons: Dict[str, np.ndarray],
    zone_live_pcu: Dict[str, float],
    zone_live_counts: Dict[str, int],
    tracked_objects: List[Dict[str, Any]],
    frame_class_counts: Dict[str, int],
    total_pcu: float,
    recommended_green_sec: float,
    avg_speed_kmh: float,
    timestamp_sec: float,
) -> np.ndarray:
    h, w = frame.shape[:2]
    overlay = frame.copy()

    for idx, (zone_name, poly) in enumerate(roi_polygons.items()):
        color = ZONE_COLORS_BGR[idx % len(ZONE_COLORS_BGR)]
        cv2.fillPoly(overlay, [poly], color)
    cv2.addWeighted(overlay, 0.16, frame, 0.84, 0, frame)

    for idx, (zone_name, poly) in enumerate(roi_polygons.items()):
        color = ZONE_COLORS_BGR[idx % len(ZONE_COLORS_BGR)]
        cv2.polylines(frame, [poly], isClosed=True, color=color, thickness=2, lineType=cv2.LINE_AA)

        anchor_x = int(np.min(poly[:, 0])) + 8
        anchor_y = max(76, int(np.min(poly[:, 1])) + 24)
        badge_text = (
            f"{zone_name} | {zone_live_counts.get(zone_name, 0)} veh | "
            f"PCU {zone_live_pcu.get(zone_name, 0.0):.1f}"
        )
        (tw, th), _ = cv2.getTextSize(badge_text, cv2.FONT_HERSHEY_SIMPLEX, 0.48, 1)
        cv2.rectangle(
            frame,
            (anchor_x - 6, anchor_y - th - 6),
            (anchor_x + tw + 8, anchor_y + 6),
            (15, 23, 42),
            -1,
        )
        cv2.rectangle(
            frame,
            (anchor_x - 6, anchor_y - th - 6),
            (anchor_x + tw + 8, anchor_y + 6),
            color,
            1,
        )
        cv2.putText(
            frame,
            badge_text,
            (anchor_x, anchor_y),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.48,
            (241, 245, 249),
            1,
            cv2.LINE_AA,
        )

    for obj in tracked_objects:
        x1, y1, x2, y2 = obj["bbox"]
        cls_name = obj["class_name"]
        tid = obj["track_id"]
        speed = obj["speed_kmh"]
        color = CLASS_COLORS_BGR.get(cls_name, (226, 232, 240))

        cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2, lineType=cv2.LINE_AA)
        cx = int((x1 + x2) * 0.5)
        cv2.circle(frame, (cx, y2), 3, color, -1, lineType=cv2.LINE_AA)

        label = f"#{tid} {cls_name} {speed:.0f} km/h"
        (lw, lh), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.44, 1)
        label_y = max(y1 - 6, 72)
        cv2.rectangle(
            frame,
            (x1, label_y - lh - 6),
            (min(w - 2, x1 + lw + 8), label_y + 3),
            color,
            -1,
        )
        cv2.putText(
            frame,
            label,
            (x1 + 4, label_y - 2),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.44,
            (10, 15, 28),
            1,
            cv2.LINE_AA,
        )

    hud_h = 62
    hud_overlay = frame.copy()
    cv2.rectangle(hud_overlay, (0, 0), (w, hud_h), (11, 17, 32), -1)
    cv2.addWeighted(hud_overlay, 0.85, frame, 0.15, 0, frame)
    cv2.line(frame, (0, hud_h), (w, hud_h), (56, 189, 248), 2)

    title_str = f"NEPAL SMART TRAFFIC  |  T+{timestamp_sec:05.1f}s"
    cv2.putText(
        frame,
        title_str,
        (14, 23),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.56,
        (56, 189, 248),
        2,
        cv2.LINE_AA,
    )

    counts_str = (
        f"Bikes: {frame_class_counts['motorcycle']}   "
        f"Cars: {frame_class_counts['car']}   "
        f"Buses: {frame_class_counts['bus']}   "
        f"Trucks: {frame_class_counts['truck']}"
    )
    cv2.putText(
        frame,
        counts_str,
        (14, 48),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.50,
        (226, 232, 240),
        1,
        cv2.LINE_AA,
    )

    metrics_str = f"PCU: {total_pcu:.1f}  |  Avg: {avg_speed_kmh:.1f} km/h  |  Green: {recommended_green_sec:.0f}s"
    (mw, _), _ = cv2.getTextSize(metrics_str, cv2.FONT_HERSHEY_SIMPLEX, 0.52, 2)
    cv2.putText(
        frame,
        metrics_str,
        (max(14, w - mw - 16), 38),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.52,
        (52, 211, 153),
        2,
        cv2.LINE_AA,
    )

    return frame


def _load_yolo_model(model_name: str):
    from ultralytics import YOLO

    try:
        return YOLO(model_name), model_name
    except Exception:
        if model_name != "yolov8n.pt":
            return YOLO("yolov8n.pt"), "yolov8n.pt"
        raise


def _init_deepsort():
    import torch
    from deep_sort_realtime.deepsort_tracker import DeepSort

    use_gpu = bool(torch.cuda.is_available())
    try:
        return DeepSort(
            max_age=20,
            n_init=2,
            max_iou_distance=0.7,
            embedder="mobilenet",
            half=use_gpu,
            bgr=True,
            embedder_gpu=use_gpu,
        )
    except Exception:
        return DeepSort(
            max_age=20,
            n_init=2,
            max_iou_distance=0.7,
            embedder=None,
        )


def _compute_crop_embeddings(
    frame: np.ndarray,
    detections: List[Tuple[List[float], float, str]],
) -> List[np.ndarray]:
    h, w = frame.shape[:2]
    embeds: List[np.ndarray] = []
    for (x, y, bw, bh), _, _ in detections:
        x1 = max(0, min(w - 1, int(x)))
        y1 = max(0, min(h - 1, int(y)))
        x2 = max(x1 + 1, min(w, int(x + bw)))
        y2 = max(y1 + 1, min(h, int(y + bh)))
        crop = frame[y1:y2, x1:x2]
        if crop.size == 0:
            vec = np.zeros(48, dtype=np.float32)
            vec[0] = 1.0
            embeds.append(vec)
            continue
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        h_hist = cv2.calcHist([hsv], [0], None, [16], [0, 180]).flatten()
        s_hist = cv2.calcHist([hsv], [1], None, [16], [0, 256]).flatten()
        v_hist = cv2.calcHist([hsv], [2], None, [16], [0, 256]).flatten()
        vec = np.concatenate([h_hist, s_hist, v_hist]).astype(np.float32)
        norm = float(np.linalg.norm(vec))
        if norm > 1e-6:
            vec /= norm
        embeds.append(vec)
    return embeds


def _find_vehicle_zone(
    roi_polygons: Dict[str, np.ndarray],
    x1: int,
    y1: int,
    x2: int,
    y2: int,
) -> Optional[str]:
    cx = (x1 + x2) * 0.5
    cy = (y1 + y2) * 0.5
    by = float(y2)
    for z_name, poly in roi_polygons.items():
        if cv2.pointPolygonTest(poly, (cx, by), False) >= 0:
            return z_name
        if cv2.pointPolygonTest(poly, (cx, cy), False) >= 0:
            return z_name
    return None


def process_traffic_video(
    input_video: str | Path,
    output_video: str | Path,
    telemetry_csv: str | Path = PROJECT_ROOT / "data" / "telemetry.csv",
    summary_json: str | Path = PROJECT_ROOT / "data" / "video_summary.json",
    model_name: str = "yolo11s.pt",
    conf_threshold: float = 0.35,
    frame_skip: int = 1,
    resize: Optional[str] = "960",
    meters_per_pixel: float = DEFAULT_METERS_PER_PIXEL,
    roi_config_path: Optional[str] = None,
    roi_dict: Optional[Dict[str, List[List[float]]]] = None,
    roi_only: bool = True,
    homography_json_path: Optional[str] = None,
    homography_dims: Optional[str] = None,
    include_bicycle: bool = False,
    speed_window: int = SPEED_CONFIG["window_frames"],
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    input_path = Path(input_video)
    output_path = Path(output_video)
    telemetry_path = Path(telemetry_csv)
    summary_path = Path(summary_json)

    if not input_path.exists():
        raise FileNotFoundError(f"Input video not found: {input_path}")

    frame_skip = max(1, int(frame_skip))

    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV could not open video: {input_path}")

    source_fps = cap.get(cv2.CAP_PROP_FPS)
    if not source_fps or math.isnan(source_fps) or source_fps <= 1.0:
        source_fps = 25.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    orig_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    orig_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    out_w, out_h = parse_resize_arg(resize, orig_w, orig_h)
    out_fps = max(1.0, source_fps / frame_skip)

    if progress_callback:
        progress_callback(0, max(total_frames, 1), f"Loading YOLO ({model_name}) & DeepSORT...")

    allowed_classes = dict(COCO_VEHICLE_CLASSES)
    if include_bicycle:
        allowed_classes.update(COCO_BICYCLE_CLASS)
    allowed_class_ids = list(allowed_classes.keys())

    model, resolved_model_name = _load_yolo_model(model_name)
    tracker = _init_deepsort()

    raw_rois = load_roi_zones(roi_config_path=roi_config_path, roi_dict=roi_dict)
    roi_polygons = scale_roi_polygons(raw_rois, out_w, out_h)
    zone_names = list(roi_polygons.keys())

    homography_mat = load_homography_matrix(homography_json_path, out_w, out_h)
    if homography_mat is None and homography_dims:
        homography_mat = build_homography_from_roi(roi_polygons, homography_dims)

    effective_mpp = float(meters_per_pixel) * (orig_w / float(out_w)) if orig_w > 0 else float(meters_per_pixel)
    speed_estimator = SpeedEstimator(
        source_fps=source_fps,
        meters_per_pixel=effective_mpp,
        homography_matrix=homography_mat,
        window_frames=speed_window,
    )
    class_stabilizer = TrackClassStabilizer(lock_after_frames=12)
    timing_smoother = SignalTimingSmoother(update_interval_sec=3.0, window_sec=3.0, fps=out_fps)
    speed_hud_window: Deque[float] = deque(maxlen=max(5, int(round(out_fps * 1.5))))

    writer, used_codec = _open_video_writer(output_path, out_fps, (out_w, out_h))

    second_buckets: Dict[int, Dict[str, Dict[str, Tuple[str, List[float]]]]] = defaultdict(
        lambda: defaultdict(dict)
    )

    unique_tracks: Dict[str, str] = {}
    zone_unique_tracks: Dict[str, Dict[str, str]] = {z: {} for z in zone_names}
    all_speeds: List[float] = []
    frame_pcu_series: List[float] = []

    frame_idx = 0
    processed_frames = 0

    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break

            if frame_idx % frame_skip != 0:
                frame_idx += 1
                continue

            if (frame.shape[1], frame.shape[0]) != (out_w, out_h):
                frame = cv2.resize(frame, (out_w, out_h), interpolation=cv2.INTER_AREA)

            timestamp_sec = frame_idx / source_fps
            sec_bucket = int(timestamp_sec)

            results = model.predict(
                source=frame,
                conf=conf_threshold,
                iou=0.5,
                agnostic_nms=True,
                classes=allowed_class_ids,
                verbose=False,
            )

            detections_for_ds: List[Tuple[List[float], float, str]] = []
            if results and results[0].boxes is not None:
                boxes = results[0].boxes
                xyxy_list = boxes.xyxy.cpu().numpy()
                conf_list = boxes.conf.cpu().numpy()
                cls_list = boxes.cls.cpu().numpy().astype(int)

                for (x1, y1, x2, y2), conf_val, cls_id in zip(xyxy_list, conf_list, cls_list):
                    cls_name = allowed_classes.get(int(cls_id))
                    if not cls_name:
                        continue
                    bw = float(max(1.0, x2 - x1))
                    bh = float(max(1.0, y2 - y1))
                    detections_for_ds.append(([float(x1), float(y1), bw, bh], float(conf_val), cls_name))

            if tracker.embedder is None:
                embeds = _compute_crop_embeddings(frame, detections_for_ds)
                tracks = tracker.update_tracks(detections_for_ds, embeds=embeds)
            else:
                tracks = tracker.update_tracks(detections_for_ds, frame=frame)

            tracked_objects: List[Dict[str, Any]] = []
            active_ids: set[str] = set()
            frame_class_counts = {"motorcycle": 0, "car": 0, "bus": 0, "truck": 0}
            zone_live_counts = {z: 0 for z in zone_names}
            zone_live_pcu = {z: 0.0 for z in zone_names}
            frame_speeds: List[float] = []

            for track in tracks:
                if not track.is_confirmed() or track.time_since_update > 1:
                    continue

                tid = str(track.track_id)
                active_ids.add(tid)
                l, t, r, b = track.to_ltrb()
                x1 = max(0, min(out_w - 1, int(l)))
                y1 = max(0, min(out_h - 1, int(t)))
                x2 = max(x1 + 1, min(out_w, int(r)))
                y2 = max(y1 + 1, min(out_h, int(b)))

                raw_cls_name = track.get_det_class() or "car"
                det_conf = track.get_det_conf()
                cls_name = class_stabilizer.update(tid, raw_cls_name, det_conf if det_conf is not None else 0.5)
                csv_class = "motorcycle" if cls_name == "bicycle" else cls_name
                if csv_class not in frame_class_counts:
                    csv_class = "car"

                anchor_x = (x1 + x2) * 0.5
                anchor_y = float(y2)
                speed_kmh = speed_estimator.update(tid, frame_idx, anchor_x, anchor_y)

                assigned_zone = _find_vehicle_zone(roi_polygons, x1, y1, x2, y2)

                if roi_only and assigned_zone is None:
                    continue

                frame_class_counts[csv_class] += 1
                unique_tracks[tid] = csv_class
                frame_speeds.append(speed_kmh)
                all_speeds.append(speed_kmh)

                if assigned_zone is not None:
                    zone_live_counts[assigned_zone] += 1
                    zone_live_pcu[assigned_zone] += PCU_WEIGHTS.get(cls_name, 1.0)
                    zone_unique_tracks[assigned_zone][tid] = csv_class

                    z_bucket = second_buckets[sec_bucket][assigned_zone]
                    if tid not in z_bucket:
                        z_bucket[tid] = (csv_class, [speed_kmh])
                    else:
                        z_bucket[tid][1].append(speed_kmh)

                tracked_objects.append(
                    {
                        "track_id": tid,
                        "class_name": cls_name,
                        "bbox": (x1, y1, x2, y2),
                        "speed_kmh": speed_kmh,
                        "zone": assigned_zone,
                    }
                )

            speed_estimator.prune_stale(active_ids)

            total_pcu = compute_pcu_load(
                motorcycles=frame_class_counts["motorcycle"],
                cars=frame_class_counts["car"],
                buses=frame_class_counts["bus"],
                trucks=frame_class_counts["truck"],
            )
            frame_pcu_series.append(total_pcu)
            smoothed_pcu, smoothed_green = timing_smoother.update(timestamp_sec, total_pcu)
            if frame_speeds:
                speed_hud_window.append(float(np.mean(frame_speeds)))
            avg_frame_speed = float(np.mean(speed_hud_window)) if speed_hud_window else 0.0

            annotated = _draw_overlays(
                frame=frame,
                roi_polygons=roi_polygons,
                zone_live_pcu=zone_live_pcu,
                zone_live_counts=zone_live_counts,
                tracked_objects=tracked_objects,
                frame_class_counts=frame_class_counts,
                total_pcu=smoothed_pcu,
                recommended_green_sec=smoothed_green,
                avg_speed_kmh=avg_frame_speed,
                timestamp_sec=timestamp_sec,
            )
            writer.write(annotated)

            processed_frames += 1
            if progress_callback and (processed_frames % 5 == 0 or frame_idx + frame_skip >= total_frames):
                progress_callback(
                    min(frame_idx + 1, max(total_frames, frame_idx + 1)),
                    max(total_frames, frame_idx + 1),
                    f"Frame {frame_idx + 1}/{total_frames or '?'} (PCU: {total_pcu:.1f})",
                )

            frame_idx += 1
    finally:
        cap.release()
        writer.release()

    if progress_callback:
        progress_callback(max(total_frames, 1), max(total_frames, 1), "Encoding MP4 & writing telemetry...")

    final_codec, browser_playable = _transcode_for_browser_if_needed(output_path, used_codec)

    telemetry_path.parent.mkdir(parents=True, exist_ok=True)
    duration_sec = round(frame_idx / source_fps, 2) if frame_idx > 0 else 0.0
    max_sec = max(second_buckets.keys(), default=int(duration_sec))

    csv_columns = [
        "timestamp_sec",
        "zone",
        "motorcycles",
        "cars",
        "buses",
        "trucks",
        "total_vehicles",
        "pcu_load",
        "avg_speed_kmh",
    ]
    zone_pcu_history: Dict[str, List[float]] = {z: [] for z in zone_names}
    rows_written = 0

    with telemetry_path.open("w", newline="", encoding="utf-8") as fh:
        csv_writer = csv.DictWriter(fh, fieldnames=csv_columns)
        csv_writer.writeheader()
        for sec in range(0, max_sec + 1):
            for z_name in zone_names:
                tracks_in_sec = second_buckets.get(sec, {}).get(z_name, {})
                counts = {"motorcycle": 0, "car": 0, "bus": 0, "truck": 0}
                speeds_in_sec: List[float] = []
                for cls_key, sp_list in tracks_in_sec.values():
                    counts[cls_key] = counts.get(cls_key, 0) + 1
                    if sp_list:
                        speeds_in_sec.append(float(np.mean(sp_list)))

                total_veh = sum(counts.values())
                pcu_val = compute_pcu_load(
                    motorcycles=counts["motorcycle"],
                    cars=counts["car"],
                    buses=counts["bus"],
                    trucks=counts["truck"],
                )
                avg_sp = round(float(np.mean(speeds_in_sec)), 2) if speeds_in_sec else 0.0
                zone_pcu_history[z_name].append(pcu_val)

                csv_writer.writerow(
                    {
                        "timestamp_sec": sec,
                        "zone": z_name,
                        "motorcycles": counts["motorcycle"],
                        "cars": counts["car"],
                        "buses": counts["bus"],
                        "trucks": counts["truck"],
                        "total_vehicles": total_veh,
                        "pcu_load": pcu_val,
                        "avg_speed_kmh": avg_sp,
                    }
                )
                rows_written += 1

    unique_by_class = {"motorcycle": 0, "car": 0, "bus": 0, "truck": 0}
    for cls_key in unique_tracks.values():
        unique_by_class[cls_key] = unique_by_class.get(cls_key, 0) + 1

    zone_breakdown: Dict[str, Any] = {}
    recommended_green_times: Dict[str, float] = {}
    for z_name in zone_names:
        z_classes = {"motorcycle": 0, "car": 0, "bus": 0, "truck": 0}
        for cls_key in zone_unique_tracks[z_name].values():
            z_classes[cls_key] = z_classes.get(cls_key, 0) + 1
        avg_z_pcu = round(float(np.mean(zone_pcu_history[z_name])), 2) if zone_pcu_history[z_name] else 0.0
        peak_z_pcu = round(float(np.max(zone_pcu_history[z_name])), 2) if zone_pcu_history[z_name] else 0.0
        rec_green = compute_adaptive_green_time(avg_z_pcu)
        recommended_green_times[z_name] = rec_green
        zone_breakdown[z_name] = {
            "unique_vehicles": len(zone_unique_tracks[z_name]),
            "by_class": z_classes,
            "avg_pcu_load": avg_z_pcu,
            "peak_pcu_load": peak_z_pcu,
            "recommended_green_sec": rec_green,
        }

    elapsed_sec = round(time.perf_counter() - t0, 2)
    summary: Dict[str, Any] = {
        "source_video": input_path.name,
        "output_video": output_path.name,
        "output_video_url": f"/outputs/{output_path.name}",
        "telemetry_csv": str(telemetry_path.relative_to(PROJECT_ROOT)).replace("\\", "/")
        if telemetry_path.is_relative_to(PROJECT_ROOT)
        else str(telemetry_path),
        "processed_at": datetime.now(timezone.utc).isoformat(),
        "model_used": resolved_model_name,
        "duration_sec": duration_sec,
        "source_fps": round(float(source_fps), 2),
        "output_fps": round(float(out_fps), 2),
        "frame_skip": frame_skip,
        "processed_frames": processed_frames,
        "resolution": f"{out_w}x{out_h}",
        "codec": final_codec,
        "browser_playable": browser_playable,
        "meters_per_pixel": meters_per_pixel,
        "roi_only": roi_only,
        "roi_zones": raw_rois,
        "unique_vehicles_total": len(unique_tracks),
        "unique_by_class": unique_by_class,
        "avg_pcu_load": round(float(np.mean(frame_pcu_series)), 2) if frame_pcu_series else 0.0,
        "peak_pcu_load": round(float(np.max(frame_pcu_series)), 2) if frame_pcu_series else 0.0,
        "avg_speed_kmh": round(float(np.mean(all_speeds)), 2) if all_speeds else 0.0,
        "telemetry_rows": rows_written,
        "zone_breakdown": zone_breakdown,
        "recommended_green_times": recommended_green_times,
        "processing_time_sec": elapsed_sec,
    }

    summary_path.parent.mkdir(parents=True, exist_ok=True)
    with summary_path.open("w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2)

    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Process traffic CCTV video into annotated MP4 and CSV telemetry")
    parser.add_argument("--input", "-i", required=True, help="Input traffic .mp4 path")
    parser.add_argument(
        "--output",
        "-o",
        default=None,
        help="Output annotated .mp4 path (default: outputs/<input_stem>_annotated.mp4)",
    )
    parser.add_argument(
        "--telemetry-csv",
        default=str(PROJECT_ROOT / "data" / "telemetry.csv"),
        help="Per-second CSV output path",
    )
    parser.add_argument(
        "--summary-json",
        default=str(PROJECT_ROOT / "data" / "video_summary.json"),
        help="Summary JSON output path",
    )
    parser.add_argument("--model", default="yolo11s.pt", help="YOLO weights file")
    parser.add_argument("--conf", type=float, default=0.35, help="Confidence threshold")
    parser.add_argument("--frame-skip", type=int, default=1, help="Process every Nth frame")
    parser.add_argument("--resize", default="960", help="Target width, WxH, or 0 for original")
    parser.add_argument("--meters-per-pixel", type=float, default=DEFAULT_METERS_PER_PIXEL, help="Meters per pixel scale")
    parser.add_argument("--select-roi", action="store_true", help="Click 4 points on first frame to define 1+ approach zones")
    parser.add_argument("--roi-config", default=None, help="JSON file with ROI zone polygons")
    parser.add_argument("--all-frame", action="store_true", help="Draw and count detections outside ROI zones too")
    parser.add_argument("--homography-json", default=None, help="JSON file with 4-point homography calibration")
    parser.add_argument("--homography-dims", default=None, help="Real road dimensions WIDTHxLENGTH in meters for 4-point ROI, e.g. 7x25")
    parser.add_argument("--include-bicycle", action="store_true", help="Include bicycle detections")
    parser.add_argument("--speed-window", type=int, default=SPEED_CONFIG["window_frames"], help="Rolling window frames")
    return parser


def main() -> None:
    args = build_arg_parser().parse_args()
    in_path = Path(args.input)
    out_path = Path(args.output) if args.output else (PROJECT_ROOT / "outputs" / f"{in_path.stem}_annotated.mp4")

    roi_dict: Optional[Dict[str, List[List[float]]]] = None
    if args.select_roi:
        saved_roi_path = PROJECT_ROOT / "data" / f"{in_path.stem}_roi.json"
        roi_dict = select_roi_interactive(
            video_path=in_path,
            resize=args.resize,
            save_json_path=saved_roi_path,
        )
        print(f"Saved selected ROI to {saved_roi_path}")

    def _cli_progress(current: int, total: int, msg: str) -> None:
        pct = min(100.0, (current / max(total, 1)) * 100.0)
        print(f"\r[{pct:5.1f}%] {msg:<68}", end="", flush=True)

    summary = process_traffic_video(
        input_video=in_path,
        output_video=out_path,
        telemetry_csv=args.telemetry_csv,
        summary_json=args.summary_json,
        model_name=args.model,
        conf_threshold=args.conf,
        frame_skip=args.frame_skip,
        resize=args.resize,
        meters_per_pixel=args.meters_per_pixel,
        roi_config_path=args.roi_config,
        roi_dict=roi_dict,
        roi_only=not args.all_frame,
        homography_json_path=args.homography_json,
        homography_dims=args.homography_dims,
        include_bicycle=args.include_bicycle,
        speed_window=args.speed_window,
        progress_callback=_cli_progress,
    )
    print("\nDone.")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
