# Nepal Smart Traffic Light System

Software retrofit for Kathmandu intersections consisting of:
1. A web simulation comparing **Fixed-Timing** vs. **Smart Adaptive PCU-Weighted** traffic lights on an identical 4-way crossroad, saving run-wide averages to `data/simulation_summary.csv` with one-click CSV export.
2. A standalone CLI computer vision pipeline (`cv_pipeline/process_video.py`) running YOLO + DeepSORT + 4-point ROI selection + speed and PCU logging on road CCTV `.mp4` videos.

## Setup

```bash
cd nepal-smart-traffic
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Run the Simulation Website:

```bash
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000`.
- Run averages are auto-saved to `data/simulation_summary.csv` and downloadable anytime via **Export CSV**.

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
├── app.py
├── requirements.txt
├── README.md
├── cv_pipeline/
│   ├── __init__.py
│   ├── config.py
│   └── process_video.py
├── data/
│   └── simulation_summary.csv
└── static/
    ├── index.html
    └── js/
        └── simulation.js
```
