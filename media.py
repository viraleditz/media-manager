#!/usr/bin/env python3
"""Viral Editz model-independent local runner. See SKILL.md for the operator workflow."""
import argparse
import hashlib
import itertools
import json
import math
import os
import sys
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from vemedia.store import (
    VIDEO,
    archive_path,
    command,
    exclusive,
    ingest,
    prepare,
    read,
    save,
    verify,
    analysis_dir,
    checksum,
)
from vemedia.sync import align, compare
from vemedia.render import spans, render_one
from vemedia.handoff import handoff, transcribe, deliver


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--job",
        required=True,
        type=Path,
        help="Private shoot folder outside source folders.",
    )
    cmds = p.add_subparsers(dest="action", required=True)
    c = cmds.add_parser(
        "start", help="Ingest, verify and prepare a shoot in one command."
    )
    c.add_argument("sources", nargs="+", metavar="LABEL=FOLDER")
    c.add_argument("--jobs", type=int, default=2)
    c = cmds.add_parser(
        "ingest", help="Stream sources to an independently verified archive."
    )
    c.add_argument("sources", nargs="+", metavar="LABEL=FOLDER")
    cmds.add_parser("verify", help="Read back every archived file and compare SHA-256.")
    c = cmds.add_parser(
        "prepare", help="Decode each unique recording once for analysis."
    )
    c.add_argument("--jobs", type=int, default=2)
    c = cmds.add_parser(
        "frame", help="Extract a still at a source-relative time for editorial review."
    )
    c.add_argument("source")
    c.add_argument("seconds", type=float)
    c = cmds.add_parser(
        "match",
        help="Measure sync and per-channel audio evidence from two camera recordings.",
    )
    c.add_argument("a")
    c.add_argument("b")
    c.add_argument(
        "--offset-hint", type=float, help="Approximate B time minus A time, in seconds."
    )
    c.add_argument("--range-seconds", type=float, default=15)
    c = cmds.add_parser(
        "solo-plan",
        help="Prepare a native-timeline mic and noise repair decision for a single recording.",
    )
    c.add_argument("source")
    c = cmds.add_parser(
        "discover", help="Find verified matches among cross-camera recordings."
    )
    c.add_argument(
        "--pairs",
        type=Path,
        help="Optional JSON list with a, b, and optional offset_hint for each candidate.",
    )
    c.add_argument("--range-seconds", type=float, default=15)
    c = cmds.add_parser("audition", help="Export aligned A/B samples for listening.")
    c.add_argument("decision", type=Path)
    c.add_argument("--start", required=True, type=float)
    c.add_argument("--seconds", type=float, default=8)
    c = cmds.add_parser(
        "render",
        help="Create and verify editor copies for the supplied reviewed decisions.",
    )
    c.add_argument("decisions", nargs="+", type=Path)
    c.add_argument("--jobs", type=int, default=1)
    c = cmds.add_parser(
        "transcribe",
        help="Optional private transcription using whisper.cpp and a local model.",
    )
    c.add_argument("--model", type=Path, required=True)
    c.add_argument("--executable", default="whisper-cli")
    c = cmds.add_parser(
        "handoff", help="Write the editor guide, original index and ranked cuts."
    )
    c.add_argument("--review", type=Path)
    c.add_argument(
        "--exclusions",
        type=Path,
        help="Client do-not-use ranges on each applicable angle.",
    )
    c.add_argument(
        "--issues",
        type=Path,
        help="Timestamped human or operator-reviewed audio findings.",
    )
    c.add_argument(
        "--folder-url",
        help="Verified team folder link to include in the local message draft.",
    )
    c = cmds.add_parser(
        "deliver",
        help="Upload verified media to an explicitly named team rclone folder.",
    )
    c.add_argument("--remote", required=True)
    c.add_argument("--team-email", required=True)
    c.add_argument(
        "--reuse-from",
        help="Previous approved edition of this shoot on the same remote.",
    )
    return p


def match_pair(job, a, b, hint, step):
    if (
        not math.isfinite(step)
        or step <= 0
        or hint is not None
        and not math.isfinite(hint)
    ):
        raise ValueError("Invalid time argument")
    entries = read(job / "inventory.json")
    key = hashlib.sha256(
        json.dumps(
            [a, b, entries[a]["sha256"], entries[b]["sha256"], hint, step]
        ).encode()
    ).hexdigest()[:20]
    dest = job / "decisions" / (key + ".json")
    if not dest.exists():
        found = align(job, a, b, hint)
        ranges = compare(job, found, step)
        save(dest, {"match": found, "ranges": ranges})
        save(job / "matches" / (key + ".json"), found)
    return {"decision": str(dest), "verified": read(dest)["match"]["verified"]}


def run(args):
    job = args.job.expanduser().resolve()
    if args.action in ("start", "ingest"):
        job.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not job.is_dir():
        raise ValueError("Choose the job folder created by ingest.")
    with exclusive(job):
        if (
            args.action in ("start", "ingest", "render", "handoff")
            and (job / "delivery.json").exists()
        ):
            save(job / "delivery.json", {"verified": False, "pending": args.action})
        if args.action == "start":
            if args.jobs < 1:
                raise ValueError("Worker count must be positive")
            checked_now = {}
            return {
                "intake": ingest(job, args.sources, checked_now),
                "archive": verify(job, checked_now),
                "analysis": prepare(job, args.jobs),
            }
        if args.action == "ingest":
            return ingest(job, args.sources)
        if args.action == "verify":
            return verify(job)
        if args.action == "prepare":
            return prepare(job, args.jobs)
        if args.action == "frame":
            e = read(job / "inventory.json")[args.source]
            cache = analysis_dir(job, e)
            duration = read(cache / "probe.json")["duration"]
            if not math.isfinite(args.seconds) or not 0 <= args.seconds < duration:
                raise ValueError("Choose a time inside the recording")
            out = cache / f"frame-{args.seconds:.6f}.jpg"
            if not out.is_file():
                command(
                    "ffmpeg",
                    "-v",
                    "error",
                    "-nostdin",
                    "-y",
                    "-ss",
                    args.seconds,
                    "-i",
                    archive_path(job, args.source),
                    "-map",
                    "0:v:0",
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=640:-2",
                    "-q:v",
                    3,
                    out,
                )
            if not out.is_file() or not out.stat().st_size:
                raise ValueError("No frame decoded at this time")
            return {"source": args.source, "time": args.seconds, "frame": str(out)}
        if args.action == "match":
            return match_pair(job, args.a, args.b, args.offset_hint, args.range_seconds)
        if args.action == "solo-plan":
            entries = read(job / "inventory.json")
            entry = entries[args.source]
            info = read(analysis_dir(job, entry) / "probe.json")
            if not info["channels"]:
                raise ValueError(
                    "No recorded audio stream for a native repair. Check a verified alternate or prepare a pickup."
                )
            key = hashlib.sha256(
                ("native:" + args.source + ":" + entry["sha256"]).encode()
            ).hexdigest()[:20]
            path = job / "decisions" / (key + ".json")
            if not path.exists():
                m = {
                    "kind": "single_source",
                    "verified": False,
                    "a": args.source,
                    "b": args.source,
                    "rate": 1,
                    "offset": 0,
                    "a_sha256": entry["sha256"],
                    "b_sha256": entry["sha256"],
                    "start": 0,
                    "end": info["duration"],
                }
                save(
                    path,
                    {
                        "match": m,
                        "ranges": [
                            {
                                "start": 0,
                                "end": info["duration"],
                                "use": None,
                                "listening_note": "",
                            }
                        ],
                    },
                )
                save(job / "matches" / (key + ".json"), m)
            return {"decision": str(path), "timeline": "single recorded source"}
        if args.action == "discover":
            entries = read(job / "inventory.json")
            pairs = (
                read(args.pairs)
                if args.pairs
                else (
                    {"a": a, "b": b}
                    for a, b in itertools.combinations(
                        [
                            k
                            for k in entries
                            if Path(k).suffix.lower() in VIDEO
                            and read(analysis_dir(job, entries[k]) / "probe.json")[
                                "channels"
                            ]
                        ],
                        2,
                    )
                    if entries[a]["camera"] != entries[b]["camera"]
                )
            )
            result = [
                match_pair(
                    job,
                    pair["a"],
                    pair["b"],
                    pair.get("offset_hint"),
                    args.range_seconds,
                )
                for pair in pairs
            ]
            save(job / "discovery.json", result)
            return {
                "tested": len(result),
                "verified": sum(r["verified"] for r in result),
                "results": str(job / "discovery.json"),
            }
        if args.action == "audition":
            m = read(args.decision)["match"]
            if (
                not m.get("verified")
                or not math.isfinite(args.start)
                or not math.isfinite(args.seconds)
                or args.seconds <= 0
                or not m["start"] <= args.start < m["end"]
            ):
                raise ValueError("Choose a time within the verified interval")
            duration = min(args.seconds, m["end"] - args.start)
            entries = read(job / "inventory.json")
            outputs = []
            for label in ("a", "b"):
                k = m[label]
                info = read(analysis_dir(job, entries[k]) / "probe.json")
                r, d = (1.0, 0.0) if label == "a" else (m["rate"], m["offset"])
                t = (r * args.start + d) - info["audio_offset"]
                target = (
                    job
                    / "auditions"
                    / f"{args.decision.stem}-{args.start:.3f}-{label}.wav"
                )
                target.parent.mkdir(exist_ok=True)
                command(
                    "ffmpeg",
                    "-v",
                    "error",
                    "-nostdin",
                    "-y",
                    "-i",
                    archive_path(job, k),
                    "-map",
                    f"0:{info['audio_stream']}",
                    "-af",
                    f"atrim=start={max(0,t)}:duration={duration*r},asetpts=PTS-STARTPTS,atempo={r}",
                    "-ar",
                    "48000",
                    "-c:a",
                    "pcm_s16le",
                    target,
                )
                outputs.append(str(target))
            return {"synchronized_auditions": outputs}
        if args.action == "render":
            state = job / "Internal" / "render-state.json"
            save(
                state,
                {"state": "incomplete", "decisions": [str(p) for p in args.decisions]},
            )
            save(job / "handoff.json", {"ready": False})
            if args.jobs < 1:
                raise ValueError("Worker count must be positive")
            docs = [read(f) for f in args.decisions]
            for f, d in zip(args.decisions, docs):
                evidence = job / "matches" / (f.stem + ".json")
                if not evidence.is_file() or read(evidence) != d["match"]:
                    raise ValueError(
                        "Decision must use the unchanged measured match from this job"
                    )
            by_file = spans(job, docs)
            if not by_file:
                raise ValueError("No reviewed mic ranges to render")
            with ThreadPoolExecutor(max_workers=args.jobs) as pool:
                r = list(pool.map(lambda k: render_one(job, k, by_file[k]), by_file))
            # The argument list is a complete edition. Previous copies remain on disk.
            save(job / "active-edits.json", {x["source"]: x for x in r})
            save(
                state,
                {"state": "checked", "decisions": [str(p) for p in args.decisions]},
            )
            return {
                "verified_editor_copies": len(r),
                "audio_check_windows": sum(
                    len(x["audio_validation_windows"]) for x in r
                ),
            }
        if args.action == "transcribe":
            transcribe(job, args.model, args.executable)
            return {"finished": True}
        if args.action == "handoff":
            return handoff(
                job, args.review, args.issues, args.folder_url, args.exclusions
            )
        if args.action == "deliver":
            return deliver(job, args.remote, args.team_email, args.reuse_from)


def main(args):
    started = datetime.now(timezone.utc)
    result = None
    try:
        result = run(args)
        return result
    finally:
        job = args.job.expanduser().resolve()
        if (job / "inventory.json").is_file():
            event = {
                "action": args.action,
                "started": started.isoformat(),
                "finished": datetime.now(timezone.utc).isoformat(),
                "verified": bool(result and result.get("verified") is True),
            }
            directory = job / "Internal"
            directory.mkdir(exist_ok=True)
            with (directory / "stage-times.jsonl").open("a", encoding="utf-8") as log:
                log.write(json.dumps(event) + "\n")


if __name__ == "__main__":
    try:
        result = main(parser().parse_args())
        print(json.dumps(result, indent=2, allow_nan=False))
        if result.get("ready") is False:
            sys.exit(3)
    except (ValueError, OSError, KeyError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        sys.exit(1)
