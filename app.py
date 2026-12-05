from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Dict, List

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DATA_DIR = BASE_DIR / "data"
SIM_CSV_PATH = DATA_DIR / "simulation_summary.csv"

CSV_COLUMNS = ["metric", "fixed_timed", "smart_adaptive", "change_pct"]

DATA_DIR.mkdir(parents=True, exist_ok=True)
STATIC_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Kathmandu Traffic Signal Simulation", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class SimulationPayload(BaseModel):
    rows: List[Dict[str, Any]]


@app.get("/")
async def serve_index() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.post("/api/simulation/save")
async def save_simulation_csv(payload: SimulationPayload) -> Dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with SIM_CSV_PATH.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in payload.rows:
            writer.writerow({col: row.get(col, "") for col in CSV_COLUMNS})
    return {"saved": True, "rows": len(payload.rows), "path": "data/simulation_summary.csv"}


@app.get("/api/simulation/export")
async def export_simulation_csv() -> FileResponse:
    if not SIM_CSV_PATH.exists():
        raise HTTPException(status_code=404, detail="No simulation data saved yet.")
    return FileResponse(str(SIM_CSV_PATH), media_type="text/csv", filename="simulation_comparison.csv")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="127.0.0.1", port=8000)
