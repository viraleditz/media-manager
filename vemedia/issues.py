"""Report objective signal defects and reviewed listening findings to editors."""

from pathlib import Path
import math
import numpy as np
from .store import RATE, VIDEO, analysis_dir, audio_data, read
from .audibility import QUIET_DBFS, stats

SEVERITY = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def source_ranges(job, key, entries, channel=None, gain=0):
    """Detect sustained silence and clipping in the audio actually selected for a picture."""
    info = read(analysis_dir(job, entries[key]) / "probe.json")
    if not info["channels"]:
        return [("missing audio stream", 0.0, info["duration"])]
    _, pcm = audio_data(job, key, entries)
    flags = []
    for start in range(0, len(pcm), RATE):
        y = np.asarray(pcm[start : start + RATE], dtype=np.float32) / 32768
        if channel is not None:
            y = y[:, channel : channel + 1]
        if len(y) < 0.25 * RATE:
            continue
        kind = None
        if np.max(np.abs(y)) < 0.00032:
            kind = "near-silence on every measured channel"
        elif np.min(np.mean(np.abs(y) >= 0.99, axis=0)) > 0.02:
            kind = "sustained high peaks on all measured channels"
        elif y.shape[1] == 2:
            energy = np.mean(y * y, axis=0)
            if max(energy) > 1e-5 and min(energy) < max(energy) * 0.001:
                kind = "one stereo channel is near its floor"
            elif (
                min(energy) > 1e-6
                and np.mean(y[:, 0] * y[:, 1]) / np.sqrt(energy[0] * energy[1]) < -0.85
            ):
                kind = "opposed stereo channels may cancel in mono"
        if kind is None:
            activity = stats(np.mean(y, axis=1) * 32768)
            if (
                activity
                and -63 < activity[0]
                and activity[0] + gain < QUIET_DBFS
                and activity[1] >= 7
            ):
                kind = "low active level on possible dialogue"
        if kind:
            lo = max(0.0, start / RATE + info["audio_offset"])
            hi = min(info["duration"], (start + len(y)) / RATE + info["audio_offset"])
            if hi <= lo:
                continue
            if flags and flags[-1][0] == kind and abs(flags[-1][2] - lo) < 0.01:
                flags[-1] = (kind, flags[-1][1], hi)
            else:
                flags.append((kind, lo, hi))
    return [r for r in flags if r[2] - r[1] >= 1.5]


def validate_manual(job, entries, renders, key, row):
    info = read(analysis_dir(job, entries[key]) / "probe.json")
    if row.get("status") not in (
        "repaired",
        "improved",
        "unresolved",
        "intentional",
        "checked",
        "review",
        "unrecoverable",
    ):
        raise ValueError("Unknown issue status")
    if row.get("severity") not in SEVERITY:
        raise ValueError("Unknown issue severity")
    if not all(
        isinstance(row.get(k), str) and row[k].strip()
        for k in ("type", "attempted", "remaining")
    ):
        raise ValueError(
            "Each issue needs a type, manager action attempted and remaining condition"
        )
    start, end = row["start"], row["end"]
    if not 0 <= start < end <= info["duration"] + 0.001:
        raise ValueError("Audio issue outside its source interval")
    if row["status"] == "checked" and (
        row["type"] != "native audio check"
        or start != 0
        or abs(end - info["duration"]) > 0.01
        or row.get("checked_output_sha256") != entries[key]["sha256"]
    ):
        raise ValueError(
            "A native audio check covers the full recording and must identify its archive SHA-256"
        )
    if row["status"] in ("improved", "repaired"):
        editor = renders.get(key)
        if not editor or row.get("checked_output_sha256") != editor["sha256"]:
            raise ValueError(
                "Repair status requires a listening check against the active rendered checksum"
            )
        cover = sum(
            max(0.0, min(r["end"], end) - max(r["start"], start))
            for r in editor["segments"]
            if r.get("basis")
        )
        if cover + 0.002 < end - start:
            raise ValueError("Claimed repair extends outside approved rendered ranges")
    if (
        row["status"] == "intentional"
        and row.get("checked_output_sha256") != renders.get(key, entries[key])["sha256"]
    ):
        raise ValueError(
            "Verify intentional ambience or silence by listening to the selected file and recording its checksum"
        )
    return {
        **row,
        "source": key,
        "evidence": "listening review",
        "hold": bool(row.get("hold")),
    }


def collect(job, entries, renders, manual):
    findings = []
    for r in manual:
        key = r["source"]
        if key not in entries or Path(key).suffix.lower() not in VIDEO:
            raise ValueError("Audio issue needs a video source")
        findings.append(validate_manual(job, entries, renders, key, r))
    flags = {}
    for key in entries:
        if Path(key).suffix.lower() not in VIDEO:
            continue
        meta = read(analysis_dir(job, entries[key]) / "probe.json")
        seq = (
            renders[key]["segments"]
            if key in renders
            else [
                {
                    "source": key,
                    "start": 0.0,
                    "end": meta["duration"],
                    "ratio": 1.0,
                    "shift": 0.0,
                    "gain": 0.0,
                }
            ]
        )
        for r in seq:
            donor = r["source"]
            selection = (donor, r.get("channel"), r.get("gain", 0))
            if selection not in flags:
                flags[selection] = source_ranges(
                    job, donor, entries, r.get("channel"), r.get("gain", 0)
                )
            for kind, lo, hi in flags[selection]:
                if (
                    kind == "low active level on possible dialogue"
                    and r.get("audibility", {}).get("content") == "ambience"
                ):
                    continue
                start = max(r["start"], (lo - r["shift"]) / r["ratio"])
                end = min(r["end"], (hi - r["shift"]) / r["ratio"])
                if end - start < 1.5:
                    continue
                if any(
                    f["source"] == key
                    and f["type"] == kind
                    and f["status"] != "repaired"
                    and f["start"] <= start + 0.01
                    and f["end"] >= end - 0.01
                    for f in findings
                ):
                    continue
                quiet = (
                    "silence" in kind or "missing" in kind or "low active level" in kind
                )
                channel_issue = "stereo channel" in kind
                findings.append(
                    {
                        "source": key,
                        "start": start,
                        "end": end,
                        "type": kind,
                        "severity": "high" if quiet else "medium",
                        "status": "unresolved",
                        "attempted": "Checked the selected recording; no verified repair is recorded for this span.",
                        "remaining": (
                            "Speech may be inaudible."
                            if quiet
                            else (
                                "The stereo presentation may obscure the target voice."
                                if channel_issue
                                else "Distortion may remain."
                            )
                        ),
                        "manager_action": (
                            "Check for intended B-roll. If dialogue is required, find a clean alternate or hold the cut."
                            if quiet
                            else (
                                "Listen to left and right independently; select the clean channel and check the mono render."
                                if channel_issue
                                else "Listen to the source and alternate channels; use a clean alternate if available."
                            )
                        ),
                        "hold": quiet,
                        "evidence": "signal measurement of selected track",
                    }
                )
        if key in renders and renders[key]["levels"]["flag_hot_peak"]:
            if any(
                f["source"] == key
                and f["type"] == "hot true peak"
                and f["status"] != "repaired"
                and f["start"] <= 0.01
                and f["end"] >= meta["duration"] - 0.01
                for f in findings
            ):
                continue
            findings.append(
                {
                    "source": key,
                    "start": 0.0,
                    "end": meta["duration"],
                    "type": "hot true peak",
                    "severity": "medium",
                    "status": "unresolved",
                    "attempted": "Measured final editor-copy true peak.",
                    "remaining": "Programme peak exceeds -1 dBTP.",
                    "manager_action": "Check hot passages; adjust gain or limiting and verify the exported peak.",
                    "hold": False,
                    "evidence": "rendered programme measurement",
                }
            )
    findings.sort(
        key=lambda r: (
            r["status"] in ("repaired", "intentional"),
            SEVERITY[r["severity"]],
            r["source"],
            r["start"],
        )
    )
    return findings
