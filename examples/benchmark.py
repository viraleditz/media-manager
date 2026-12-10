"""Compare identical cold local workflows; no cloud calls and no client material."""

import argparse
import hashlib
import json
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from examples.demo import make
from media import main, parser
from vemedia.store import read, save


def run(job, src, rows, jobs):
    call = lambda *argv: main(parser().parse_args(["--job", str(job), *argv]))
    start = time.perf_counter()
    call("ingest", f'A={src/"A"}', f'B={src/"B"}')
    call("verify")
    call("prepare", "--jobs", str(jobs))
    decisions = []
    for n in range(len(rows)):
        a = f"A/take{n}.mov"
        b = f"B/take{n}.mov"
        d = call("match", a, b, "--range-seconds", "6")
        assert d["verified"]
        path = Path(d["decision"])
        data = read(path)
        for i, row in enumerate(data["ranges"]):
            row.update(
                use="a" if i == 0 else "b",
                channel=0,
                listening_note="Known synthetic microphone switch.",
            )
        save(path, data)
        decisions.append(str(path))
    verified = call("render", *decisions, "--jobs", str(jobs))
    if not call("handoff", "--review", str(src / "review.json"))["ready"]:
        raise RuntimeError("Synthetic editor handoff has an unresolved repair")
    elapsed = time.perf_counter() - start
    receipts = read(job / "active-edits.json")
    outputs = {k: r["sha256"] for k, r in receipts.items()}
    return elapsed, verified["audio_check_windows"], outputs


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--takes", type=int, default=5)
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    results = {"sequential": [], "parallel": []}
    reference = None
    windows = 0
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / "fixtures"
        rows = [make(src, n) for n in range(args.takes)]
        save(src / "review.json", rows)
        for n in range(args.rounds):
            for label in (
                ("sequential", "parallel") if n % 2 == 0 else ("parallel", "sequential")
            ):
                sec, windows, outputs = run(
                    root / f"{label}-{n}",
                    src,
                    rows,
                    1 if label == "sequential" else args.workers,
                )
                if reference is None:
                    reference = outputs
                if reference != outputs:
                    raise RuntimeError("Output files differed across settings")
                results[label].append(round(sec, 4))
                print(label, n + 1, round(sec, 3), flush=True)
    m = {k: statistics.median(v) for k, v in results.items()}
    report = {
        "platform": platform.system() + " " + platform.machine(),
        "python": platform.python_version(),
        "cold_job_each_run": True,
        "takes": args.takes,
        "angle_files": 2 * args.takes,
        "seconds_per_source": 14,
        "workers": args.workers,
        "seconds": results,
        "median_seconds": m,
        "speedup": round(m["sequential"] / m["parallel"], 3),
        "verified_output_files": len(reference),
        "voice_check_windows": windows,
        "outputs_identical_by_sha256": True,
        "scope": "Local ingest, archive readback, prepare, verified alignment, synthetic mic decisions, render, output QC and guide. Excludes capture import, human listening, transcript inference, network transfer and messaging.",
    }
    print(json.dumps(report, indent=2))
    if args.output:
        save(args.output, report)
