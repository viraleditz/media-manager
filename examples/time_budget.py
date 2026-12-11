"""Compare a verified shoot's wall clock and remaining upload with a target."""

import argparse
import json
import math
from datetime import datetime
from pathlib import Path


def estimate(hours, pending_gb, mbps, reserve_minutes):
    if not all(math.isfinite(v) for v in (hours, pending_gb, mbps, reserve_minutes)):
        raise ValueError("Use finite numbers")
    if hours <= 0 or mbps <= 0 or pending_gb < 0 or reserve_minutes < 0:
        raise ValueError(
            "Baseline and upload speed must be positive; sizes and reserve nonnegative"
        )
    target = hours * 1200
    available = target - reserve_minutes * 60
    minimum = pending_gb * 8000 / mbps
    return {
        "target_minutes": round(target / 60, 2),
        "upload_floor_minutes": round(minimum / 60, 2),
        "minimum_payload_mbps": (
            round(pending_gb * 8000 / available, 2) if available > 0 else None
        ),
        "fits_upload_and_reserve": minimum <= available,
    }


def elapsed(job):
    path = job / "Internal" / "stage-times.jsonl"
    events = [json.loads(line) for line in path.read_text().splitlines()]
    starts = [r["started"] for r in events if r["action"] in ("start", "ingest")]
    ends = [r["finished"] for r in events if r["action"] == "deliver" and r["verified"]]
    if not starts or not ends or not (job / "delivery.json").exists():
        return None
    if not json.loads((job / "delivery.json").read_text()).get("verified"):
        return None
    return (
        max(map(datetime.fromisoformat, ends))
        - min(map(datetime.fromisoformat, starts))
    ).total_seconds()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--baseline-hours", type=float, required=True)
    p.add_argument(
        "--pending-gb", type=float, required=True, help="Decimal GB still to transfer"
    )
    p.add_argument(
        "--upload-mbps",
        type=float,
        required=True,
        help="Measured sustained upload payload Mbps",
    )
    p.add_argument(
        "--reserve-minutes", type=float, default=0, help="Time outside the transfer"
    )
    p.add_argument(
        "--job",
        type=Path,
        help="Compare a timed job from first intake to verified Drive delivery",
    )
    args = p.parse_args()
    try:
        report = estimate(
            args.baseline_hours, args.pending_gb, args.upload_mbps, args.reserve_minutes
        )
        if args.job:
            seconds = elapsed(args.job)
            report["observed_intake_to_drive_seconds"] = seconds
            report["observed_within_target"] = (
                seconds <= args.baseline_hours * 1200 if seconds is not None else None
            )
        print(json.dumps(report, indent=2))
    except (ValueError, KeyError, OSError) as exc:
        p.exit(1, f"{exc}\n")
