# Nepal Smart Traffic Light System

Software retrofit for Kathmandu Valley intersections that reads existing road CCTV footage, computes PCU-weighted traffic demand, runs adaptive signal timing, and logs traffic telemetry without physical road sensors.

## Setup

1. Install Python dependencies:

```bash
cd nepal-smart-traffic
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

2. Generate the 24-hour Kathmandu sample telemetry file:

```bash
python data/generate_sample_data.py
```

3. Run the FastAPI server:

```bash
uvicorn app:app --host 0.0.0.0 --port 8000 --reload
```

Open `http://localhost:8000`.

## Video Processing CLI

Run the computer vision pipeline directly on an `.mp4` recording (add `--select-roi` to click 4 points on the first frame for 1 or more ways):

```bash
python cv_pipeline/process_video.py --input uploads/video.mp4 --select-roi
```

Flags:
- `--select-roi`: opens frame 1 so you can click 4 points for Approach 1 (press `Enter` for 1-way, or `N` to add more ways)
- `--all-frame`: include detections outside the selected ROI polygons (by default only vehicles inside your ROI are tracked/counted)
- `--model`: YOLO weights (`yolo11n.pt` or `yolov8n.pt`)
- `--frame-skip`: process every Nth frame for faster CPU execution
- `--resize`: output width (`960`, `640`), `WxH`, or `0` for original size
- `--meters-per-pixel`: pixel-to-meter calibration factor
- `--homography-dims`: real road dimensions `WIDTHxLENGTH` in meters for your 4-point ROI (e.g. `7x25`)
- `--homography-json`: optional 4-point ground-plane calibration JSON (`src_points`, `dst_meters`)
- `--roi-config`: custom approach zone polygons JSON
- `--include-bicycle`: include bicycle detections as 0.5 PCU
- `--conf`: detection confidence threshold (default `0.28`)

Outputs:
- Annotated browser-playable `.mp4` (H.264 via OpenCV or ffmpeg transcode)
- `data/telemetry.csv` (`timestamp_sec,zone,motorcycles,cars,buses,trucks,total_vehicles,pcu_load,avg_speed_kmh`)
- `data/video_summary.json`

## Signal Timing Formula

$$T_{\text{green}} = \text{clip}\left(T_{\min} + k \cdot \sum (\text{count}_i \times \text{PCU}_i),\; T_{\min},\; T_{\max}\right)$$

- PCU weights: motorcycle `0.5`, car `1.0`, bus/truck `2.5`
- Guardrails: $T_{\min} = 10\text{s}$, $T_{\max} = 60\text{s}$, $k = 1.8$, yellow `3s`
- Emergency override clears the opposing phase and grants immediate green to approaching ambulances
- Fail-safe toggle reverts the adaptive controller to deterministic `30s` fixed timing during camera loss or fog

## Project Layout

```text
nepal-smart-traffic/
├── app.py
├── requirements.txt
├── README.md
├── cv_pipeline/
│   ├── __init__.py
│   ├── config.py
│   └── process_video.py
├── data/
│   └── generate_sample_data.py
└── static/
    ├── index.html
    └── js/
        ├── simulation.js
        └── analytics.js
```

## Demo Walkthrough

1. Start `uvicorn app:app --port 8000` and open `http://localhost:8000`.
2. In **Live A/B Simulation**, run **Kathmandu Morning Rush** at `2x` or `5x` speed to compare wait time, queue length, throughput, fuel saved (NPR), and CO2 avoided on identical seeded arrivals.
3. Switch to **Asymmetric Bottleneck (80% E-W)**, trigger **Emergency Vehicle Override**, and toggle **Fail-Safe (Fog / Camera Loss)**.
4. In **CCTV Vision Pipeline**, upload a short `.mp4` traffic video (or show CLI output) with boxes, track IDs, speed in km/h, ROI polygons, and per-second telemetry.
5. In **City Impact & Analytics**, inspect the 24-hour Kathmandu peaks, two-wheeler share, speed-density curve, impact projections (1 / 10 / 20 chowks), and switch to **Latest Processed CCTV Video Telemetry**.
