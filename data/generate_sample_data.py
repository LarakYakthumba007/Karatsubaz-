from __future__ import annotations

import argparse
import csv
import math
import random
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cv_pipeline.config import compute_pcu_load

DEFAULT_SAMPLE_CSV = PROJECT_ROOT / "data" / "sample_kathmandu_24h.csv"


def _gaussian(x: float, mu: float, sigma: float) -> float:
    return math.exp(-0.5 * ((x - mu) / sigma) ** 2)


def _demand_multiplier(hour: float, zone_index: int) -> float:
    base = 0.08
    morning_peak = 0.88 * _gaussian(hour, 9.75, 1.15)
    midday_plateau = 0.48 * _gaussian(hour, 13.3, 2.10)
    evening_peak = 1.00 * _gaussian(hour, 17.5, 1.35)
    late_evening = 0.22 * _gaussian(hour, 20.5, 1.10)

    intensity = base + morning_peak + midday_plateau + evening_peak + late_evening

    if zone_index == 0:
        tidal = 1.16 * _gaussian(hour, 9.6, 1.6) + 0.92 * _gaussian(hour, 17.6, 1.6)
        intensity *= 0.88 + 0.28 * tidal
    else:
        tidal = 0.86 * _gaussian(hour, 9.6, 1.6) + 1.18 * _gaussian(hour, 17.6, 1.6)
        intensity *= 0.82 + 0.28 * tidal

    return max(0.06, intensity)


def generate_kathmandu_24h_dataset(
    output_path: str | Path = DEFAULT_SAMPLE_CSV,
    interval_sec: int = 300,
    seed: int = 2083,
) -> Path:
    rng = random.Random(seed)
    out_file = Path(output_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)

    zones = [
        "Approach A (North-South)",
        "Approach B (East-West)",
    ]

    columns = [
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

    with out_file.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns)
        writer.writeheader()

        for ts in range(0, 86400, interval_sec):
            hour = ts / 3600.0
            is_night_freight = hour >= 22.0 or hour < 5.5

            for z_idx, zone_name in enumerate(zones):
                demand = _demand_multiplier(hour, z_idx)
                jitter = rng.uniform(0.90, 1.12)
                total_target = max(2, int(round(48.0 * demand * jitter)))

                if is_night_freight:
                    w_bike = rng.uniform(0.44, 0.54)
                    w_car = rng.uniform(0.22, 0.28)
                    w_bus = rng.uniform(0.06, 0.11)
                    w_truck = max(0.10, 1.0 - w_bike - w_car - w_bus)
                else:
                    w_bike = rng.uniform(0.68, 0.74)
                    w_car = rng.uniform(0.16, 0.21)
                    w_bus = rng.uniform(0.06, 0.09)
                    w_truck = max(0.015, 1.0 - w_bike - w_car - w_bus)

                motorcycles = max(0, int(round(total_target * w_bike)))
                cars = max(0, int(round(total_target * w_car)))
                buses = max(0, int(round(total_target * w_bus)))
                trucks = max(0, int(round(total_target * w_truck)))
                total_vehicles = motorcycles + cars + buses + trucks

                pcu_load = compute_pcu_load(
                    motorcycles=motorcycles,
                    cars=cars,
                    buses=buses,
                    trucks=trucks,
                )

                congestion_ratio = min(1.0, pcu_load / 52.0)
                free_flow_kmh = 49.0 if is_night_freight else 45.0
                speed_kmh = free_flow_kmh * (1.0 - 0.78 * (congestion_ratio ** 1.15))
                speed_kmh += rng.uniform(-1.8, 1.8)
                speed_kmh = round(max(7.5, min(58.0, speed_kmh)), 2)

                writer.writerow(
                    {
                        "timestamp_sec": ts,
                        "zone": zone_name,
                        "motorcycles": motorcycles,
                        "cars": cars,
                        "buses": buses,
                        "trucks": trucks,
                        "total_vehicles": total_vehicles,
                        "pcu_load": pcu_load,
                        "avg_speed_kmh": speed_kmh,
                    }
                )

    return out_file


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate 24-hour Kathmandu intersection telemetry CSV")
    parser.add_argument("--output", "-o", default=str(DEFAULT_SAMPLE_CSV))
    parser.add_argument("--interval-sec", type=int, default=300)
    parser.add_argument("--seed", type=int, default=2083)
    args = parser.parse_args()
    path = generate_kathmandu_24h_dataset(
        output_path=args.output,
        interval_sec=args.interval_sec,
        seed=args.seed,
    )
    print(f"Wrote {path}")


if __name__ == "__main__":
    main()
