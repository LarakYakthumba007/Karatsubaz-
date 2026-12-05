# Nepal Smart Traffic Light System

Software retrofit for Kathmandu intersections consisting of:
1. A compact web simulation comparing **Fixed-Timing** vs. **Smart Adaptive PCU-Weighted** traffic lights on an identical 4-way crossroad, logging every second to `data/simulation_telemetry.csv` with one-click CSV export.
2. A standalone CLI computer vision pipeline (`cv_pipeline/process_video.py`) that runs YOLO + DeepSORT + 4-point ROI selection + speed & PCU logging on road CCTV `.mp4` videos.

## Setup

```bash
cd nepal-smart-traffic
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Run the Simulation Website

```bash
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000`.
- Simulation telemetry is auto-saved to `data/simulation_telemetry.csv` and downloadable anytime via **Export CSV**.

## Run the CCTV Computer Vision Pipeline (CLI)

```bash
python cv_pipeline/process_video.py --input uploads/video.mp4 --select-roi
```

Outputs:
- Annotated browser-playable `.mp4` in `outputs/`
- Per-second telemetry in `data/telemetry.csv`
- Run summary in `data/video_summary.json`

## Project Layout

```text
nepal-smart-traffic/
├── app.py                        # Minimal FastAPI server (simulation UI + CSV save/export)
├── requirements.txt
├── README.md
├── cv_pipeline/
│   ├── __init__.py
│   ├── config.py                 # PCU weights, ROI defaults, adaptive timing formula
│   └── process_video.py          # Standalone YOLO + DeepSORT + 4-point ROI CLI
├── data/
│   └── simulation_telemetry.csv  # Auto-saved simulation A/B comparison data
└── static/
    ├── index.html                # Single-page Fixed vs. Smart 4-way simulation UI
    └── js/
        └── simulation.js         # Seeded IDM physics + CSV recorder/exporter
```
