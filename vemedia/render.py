"""Render full-duration editor copies; bind each mic decision to verified inputs."""

import math
import os
import tempfile
import re
from functools import lru_cache
from pathlib import Path
import numpy as np
from .store import (
    archive_path,
    read,
    save,
    analysis_dir,
    signature,
    checksum,
    command,
    audio_data,
    RATE,
    picture_properties,
)
from .sync import ncc
from .audibility import POLICY, output_level, screen_selection
from .metadata import probe, verify_shot


@lru_cache
def graph_flag():
    ver = re.search(
        r"ffmpeg version (?:n)?(\d+)", command("ffmpeg", "-version").decode()
    )
    return (
        "-/filter_complex"
        if ver and int(ver.group(1)) >= 7
        else "-filter_complex_script"
    )


def finite(x):
    return type(x) in (int, float) and math.isfinite(x)


def spans(job, decisions):
    entries = read(job / "inventory.json")
    by_file = {}
    for decision in decisions:
        match = decision["match"]
        native = (
            match.get("kind") == "single_source"
            and match["a"] == match["b"]
            and match["rate"] == 1
            and match["offset"] == 0
        )
        if not native and not match.get("verified"):
            raise ValueError("A decision needs a verified waveform match")
        a, b = match["a"], match["b"]
        rate, offset = match["rate"], match["offset"]
        if not finite(rate) or not 0.9985 <= rate <= 1.0015 or not finite(offset):
            raise ValueError("Invalid time mapping")
        for label, k in [("a", a), ("b", b)]:
            if entries[k]["sha256"] != match[label + "_sha256"]:
                raise ValueError("Source fingerprint changed")
        for row in decision["ranges"]:
            if row.get("use") is None:
                continue
            if (
                row.get("use") not in ("a", "b")
                or not str(row.get("listening_note", "")).strip()
            ):
                raise ValueError("Select a mic after listening and record why")
            lo, hi = row["start"], row["end"]
            gain = row.get("gain_db", 0)
            denoise = row.get("denoise_db", 0)
            floor = row.get("noise_floor_db", -50)
            if (
                not finite(denoise)
                or not (denoise == 0 or 0.01 <= denoise <= 97)
                or not finite(floor)
                or not -80 <= floor <= -20
            ):
                raise ValueError(
                    "Denoise settings outside FFmpeg afftdn range; set denoise_db and measured noise_floor_db."
                )
            if (
                not all(finite(x) for x in (lo, hi, gain))
                or not match["start"] - 0.00001 <= lo < hi <= match["end"] + 0.00001
            ):
                raise ValueError("Range outside verified overlap")
            use = a if row["use"] == "a" else b
            ch = row.get("channel")
            info = read(analysis_dir(job, entries[use]) / "probe.json")
            if ch is not None and (
                type(ch) is not int or not 0 <= ch < info["channels"]
            ):
                raise ValueError("Channel unavailable")
            audition = screen_selection(job, entries, match, row)
            for target in dict.fromkeys((a, b)):
                start, end = (
                    (lo, hi)
                    if target == a
                    else (lo * rate + offset, hi * rate + offset)
                )
                ratio, shift = (
                    (1.0, 0.0)
                    if target == use
                    else ((rate, offset) if target == a else (1 / rate, -offset / rate))
                )
                by_file.setdefault(target, []).append(
                    {
                        "start": start,
                        "end": end,
                        "source": use,
                        "ratio": ratio,
                        "shift": shift,
                        "channel": ch,
                        "gain": gain,
                        "denoise_db": denoise,
                        "noise_floor_db": floor,
                        "basis": row["listening_note"],
                        "audibility": audition,
                    }
                )
    return by_file


def sequence(job, entries, target, edited):
    meta = read(analysis_dir(job, entries[target]) / "probe.json")
    duration = meta["duration"]
    cursor = 0.0
    out = []

    def native(start, end):
        return {
            "start": start,
            "end": end,
            "source": target,
            "ratio": 1.0,
            "shift": 0.0,
            "channel": None,
            "gain": 0.0,
        }

    for r0 in sorted(edited, key=lambda r: r["start"]):
        r = r0.copy()
        if (
            r["start"] < cursor - 0.001
            or r["start"] < -0.001
            or r["end"] > duration + 0.001
        ):
            raise ValueError(f"Conflicting ranges for {target}")
        r["start"] = max(cursor, r["start"])
        r["end"] = min(duration, r["end"])
        if r["start"] > cursor + 0.0001:
            out.append(native(cursor, r["start"]))
        out.append(r)
        cursor = r["end"]
    if cursor < duration - 0.0001:
        out.append(native(cursor, duration))
    compact = []
    for r in out:
        keys = (
            "source",
            "ratio",
            "shift",
            "channel",
            "gain",
            "denoise_db",
            "noise_floor_db",
            "basis",
            "audibility",
        )
        if (
            compact
            and all(compact[-1].get(k) == r.get(k) for k in keys)
            and abs(compact[-1]["end"] - r["start"]) < 0.001
        ):
            compact[-1]["end"] = r["end"]
        else:
            compact.append(r)
    return compact


def video_hash(path):
    return (
        command(
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            path,
            "-map",
            "0:v:0",
            "-c:v",
            "copy",
            "-f",
            "streamhash",
            "-hash",
            "sha256",
            "-",
        )
        .decode()
        .strip()
    )


def output_qc(job, entries, target, output, segments):
    source = archive_path(job, target)
    expected_hash = video_hash(source)
    if expected_hash != video_hash(output):
        raise ValueError("Video packet checksum differs")
    m = probe(output)
    shot = verify_shot(probe(source), m)
    audio = next(x for x in m["streams"] if x["codec_type"] == "audio")
    video = next(x for x in m["streams"] if x["codec_type"] == "video")
    original = read(analysis_dir(job, entries[target]) / "probe.json")
    if (
        picture_properties(video) != original["picture"]
        or abs(float(video["duration"]) - original["duration"]) > 0.05
    ):
        raise ValueError(
            "Picture geometry, orientation, color tags or running time changed"
        )
    if abs(float(audio["duration"]) - float(video["duration"])) > 0.1:
        raise ValueError("Output and video durations differ")
    points = []
    with tempfile.TemporaryDirectory(dir=job) as temp:
        pcm = Path(temp) / "quality.s16"
        command(
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-i",
            output,
            "-map",
            "0:a:0",
            "-ar",
            RATE,
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            "-f",
            "s16le",
            pcm,
        )
        test = np.memmap(pcm, dtype="<i2", mode="r")
        for r in segments:
            if r["end"] - r["start"] < 0.45:
                continue
            info, raw = audio_data(job, r["source"], entries)
            length = r["end"] - r["start"]
            # Check every second of longer spans, plus the short tail near a mic switch.
            centers = np.linspace(
                r["start"] + min(0.35, length * 0.2),
                r["end"] - min(0.35, length * 0.2),
                max(3, math.ceil(length) + 1),
            )
            for center in centers:
                size = min(0.7, length * 0.25)
                s = center - size / 2
                donor = (s * r["ratio"] + r["shift"] - info["audio_offset"]) * RATE
                if donor < 0:
                    continue
                wave = raw[int(donor) : int(donor + size * RATE)]
                y = (
                    wave[:, r["channel"]]
                    if r["channel"] is not None
                    else np.mean(wave, axis=1)
                )
                if len(y) < int(RATE * 0.10) or np.std(y) < 18:
                    continue
                k = int(s * RATE)
                margin = int(0.065 * RATE)
                begin = max(0, k - margin)
                x = np.array(test[begin : k + len(y) + margin])
                if len(x) < len(y):
                    continue
                hits = np.abs(ncc(x, y))
                j = int(np.argmax(hits))
                drift = (begin + j - k) / RATE
                if hits[j] < 0.38 or abs(drift) > 0.04:
                    raise ValueError(
                        f"Rendered audio disagrees with selected source at {center:.2f}s"
                    )
                active = output_level(
                    y,
                    x[j : j + len(y)],
                    r["gain"],
                    r.get("audibility", {}).get("content") == "dialogue",
                )
                points.append(
                    {
                        "at": round(center, 3),
                        "offset_ms": round(drift * 1000, 2),
                        "correlation": round(float(hits[j]), 3),
                        "rendered_active_dbfs": active,
                    }
                )
        del test
    if not points:
        raise ValueError("No audible rendered window could be independently verified")
    import subprocess, re

    levels = (
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-hide_banner",
                "-i",
                str(output),
                "-vn",
                "-af",
                "ebur128=peak=true:framelog=verbose",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            check=True,
        )
        .stderr.decode(errors="replace")
        .rsplit("Summary:", 1)[-1]
    )
    loud = re.search(r"I:\s+([-\w.]+) LUFS", levels)
    peak = re.search(r"Peak:\s+([-\w.]+) dBFS", levels)
    if not loud or not peak:
        raise ValueError("Could not measure output loudness and true peak")
    report = {
        "integrated_lufs": loud.group(1),
        "true_peak_dbfs": peak.group(1),
        "flag_hot_peak": float(peak.group(1)) > -1.0,
    }
    return {
        "video_packet_sha256": expected_hash.split("=")[-1],
        "picture": original["picture"],
        "levels": report,
        "audio_qc_policy": POLICY,
        "capture_metadata": shot,
        "audio_validation_windows": points,
    }


def render_one(job, target, edited):
    import hashlib, json

    entries = read(job / "inventory.json")
    seq = sequence(job, entries, target, edited)
    sources = list(dict.fromkeys([target] + [r["source"] for r in seq]))
    for k in sources:
        p = archive_path(job, k)
        e = entries[k]
        if signature(p) != e["archive_stat"] and checksum(p) != e["sha256"]:
            raise ValueError(f"Changed archive source: {k}")
    key = hashlib.sha256(
        json.dumps(
            [POLICY, target, seq, [entries[k]["sha256"] for k in sources]],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    # Per-version destinations keep any previously delivered copy retrievable.
    out = job / "Editor copies" / key[:16] / Path(target).with_suffix(".mov").name
    receipt = out.with_suffix(".receipt.json")
    if receipt.is_file() and out.is_file():
        checked = read(receipt)
        if (
            checked.get("plan") == key
            and checked.get("audio_qc_policy") == POLICY
            and checksum(out) == checked.get("sha256")
        ):
            return checked
        raise ValueError("Existing output differs from its receipt")
    out.parent.mkdir(parents=True, exist_ok=True)
    args = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    for k in sources:
        args += ["-i", str(archive_path(job, k))]
    filters = []
    for i, r in enumerate(seq):
        info = read(analysis_dir(job, entries[r["source"]]) / "probe.json")
        if info["audio_offset"] is None or abs(info["audio_offset"]) > 0.10:
            raise ValueError(f'Audio stream timeline needs inspection: {r["source"]}')
        start = r["start"] * r["ratio"] + r["shift"] - info["audio_offset"]
        end = r["end"] * r["ratio"] + r["shift"] - info["audio_offset"]
        duration = r["end"] - r["start"]
        idx = sources.index(r["source"])
        chain = [
            f"atrim=start={max(0,start):.8f}:end={max(0,end):.8f}",
            "asetpts=PTS-STARTPTS",
            "aresample=48000",
        ]
        if r["channel"] is not None:
            chain.append(f"pan=stereo|c0=c{r['channel']}|c1=c{r['channel']}")
        else:
            chain.append("aformat=channel_layouts=stereo")
        if abs(r["ratio"] - 1) > 1e-7:
            chain.append(f"atempo={r['ratio']:.10f}")
        if r.get("denoise_db"):
            # Pad the tail before compensating afftdn analysis latency at 48 kHz.
            chain += [
                "apad=pad_dur=0.10",
                f"afftdn=nr={r['denoise_db']:.3f}:nf={r['noise_floor_db']:.3f}",
                "atrim=start_sample=1200",
                "asetpts=PTS-STARTPTS",
            ]
        if r["gain"]:
            chain += [
                "volume=%.4fdB" % r["gain"],
                "alimiter=limit=0.7943:level=disabled:latency=1",
            ]
        if start < 0:
            chain.append(f'adelay={round(-start/r["ratio"]*48000)}S:all=1')
        chain += ["apad", f"atrim=duration={duration:.8f}", "asetpts=PTS-STARTPTS"]
        filters.append(f"[{idx}:{info['audio_stream']}]" + ",".join(chain) + f"[a{i}]")
    filters.append(
        "".join(f"[a{i}]" for i in range(len(seq)))
        + f"concat=n={len(seq)}:v=0:a=1[result]"
    )
    # Filter script avoids OS command-length limits on long jobs.
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        script = Path(temp) / "filter.txt"
        script.write_text(";".join(filters))
        draft = Path(temp) / "copy.mov"
        command(
            *args,
            graph_flag(),
            script,
            "-map",
            "0:v:0",
            "-map",
            "[result]",
            "-map",
            "0:d?",
            "-map",
            "0:s?",
            "-map_metadata",
            "0",
            "-c:v",
            "copy",
            "-c:d",
            "copy",
            "-c:s",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "256k",
            "-movflags",
            "+faststart",
            draft,
        )
        check = output_qc(job, entries, target, draft, seq)
        sha = checksum(draft)
        os.replace(draft, out)
    checked = {
        "source": target,
        "file": out.relative_to(job).as_posix(),
        "sha256": sha,
        "bytes": out.stat().st_size,
        "plan": key,
        "segments": seq,
        **check,
    }
    save(receipt, checked)
    return checked
