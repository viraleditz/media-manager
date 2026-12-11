"""Private, restartable footage inventory and content cache."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

VIDEO = {".mov", ".mp4", ".m4v", ".mkv", ".mts", ".mxf", ".avi", ".webm"}
FORMATS = VIDEO | {
    ".heic",
    ".heif",
    ".jpg",
    ".jpeg",
    ".png",
    ".dng",
    ".tif",
    ".wav",
    ".aif",
    ".aiff",
    ".flac",
    ".xml",
    ".xmp",
    ".rsv",
}
CHUNK = 4 * 1024 * 1024
RATE = 8000
VERSION = 2


def picture_properties(stream):
    fields = (
        "codec_name",
        "width",
        "height",
        "sample_aspect_ratio",
        "color_transfer",
        "color_primaries",
        "color_space",
        "color_range",
    )
    props = {key: stream.get(key) for key in fields}
    rotation = next(
        (s["rotation"] for s in stream.get("side_data_list", []) if "rotation" in s),
        stream.get("tags", {}).get("rotate", 0),
    )
    props["rotation_degrees"] = round(float(rotation)) % 360
    return props


def command(*args):
    result = subprocess.run([str(arg) for arg in args], capture_output=True)
    if result.returncode:
        raise ValueError(
            f'{args[0]} exited {result.returncode}: {result.stderr[-600:].decode(errors="replace")}'
        )
    return result.stdout


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, delete=False, mode="w", encoding="utf-8"
    ) as out:
        json.dump(value, out, ensure_ascii=False, indent=2, allow_nan=False)
        out.write("\n")
    os.replace(out.name, path)


def checksum(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def signature(path):
    st = path.stat()
    return [st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_dev, st.st_ino]


@contextmanager
def exclusive(job):
    # An OS advisory lock is released even when a process crashes.
    lock = (job / "worker.lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            if lock.tell() == 0:
                lock.write(b"0")
                lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        lock.close()


def archive_path(job, key):
    p = (job / "Originals" / key).resolve()
    if not p.is_relative_to((job / "Originals").resolve()):
        raise ValueError("Invalid source key")
    return p


def ingest(job, specs, checked_now=None):
    journal = job / "inventory.json"
    entries = read(journal) if journal.exists() else {}
    roots = read(job / "sources.json") if (job / "sources.json").exists() else {}
    for spec in specs:
        label, sep, raw = spec.partition("=")
        if (
            not sep
            or not label
            or label in {".", ".."}
            or any(c in label for c in "/\\:")
        ):
            raise ValueError("Use a camera label and folder: camera=/source")
        src = Path(raw).expanduser().resolve(strict=True)
        if not src.is_dir() or src.is_relative_to(job) or job.is_relative_to(src):
            raise ValueError("Keep the job and the source folders separate")
        if label in roots and Path(roots[label]) != src:
            raise ValueError(f"Camera label {label} already identifies another source")
        roots[label] = str(src)
        save(job / "sources.json", roots)
        for f in sorted(src.rglob("*")):
            if (
                f.is_symlink()
                or not f.is_file()
                or f.name.startswith(".")
                or f.suffix.lower() not in FORMATS
            ):
                continue
            rel = f.relative_to(src)
            if any(part.startswith(".") for part in rel.parts):
                continue
            key = (Path(label) / rel).as_posix()
            dst = archive_path(job, key)
            stamp = signature(f)
            old = entries.get(key)
            if (
                old
                and old["source_stat"] == stamp
                and dst.exists()
                and old["archive_stat"] == signature(dst)
            ):
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            with tempfile.NamedTemporaryFile(
                dir=dst.parent, delete=False, prefix=".ingest-"
            ) as out:
                temp = Path(out.name)
                try:
                    with f.open("rb") as inp:
                        while block := inp.read(CHUNK):
                            digest.update(block)
                            out.write(block)
                    out.flush()
                    os.fsync(out.fileno())
                except BaseException:
                    out.close()
                    temp.unlink(missing_ok=True)
                    raise
            try:
                sha = digest.hexdigest()
                if signature(f) != stamp or checksum(temp) != sha:
                    raise ValueError(f"Intake verification failed: {key}")
                if old and old["sha256"] != sha:
                    raise ValueError(
                        f"Source changed: {key}. Use a new job or camera label."
                    )
                if dst.exists() and checksum(dst) != sha:
                    raise ValueError(f"Existing archive differs: {key}")
                if not dst.exists():
                    os.replace(temp, dst)
                entries[key] = {
                    "camera": label,
                    "file": rel.as_posix(),
                    "bytes": stamp[0],
                    "sha256": sha,
                    "source_stat": stamp,
                    "archive_stat": signature(dst),
                }
                save(journal, entries)
                if checked_now is not None:
                    checked_now[key] = entries[key]["archive_stat"]
            finally:
                temp.unlink(missing_ok=True)
    if not entries:
        raise ValueError("No supported files found")
    return {"files": len(entries), "bytes": sum(x["bytes"] for x in entries.values())}


def verify(job, checked_now=None):
    entries = read(job / "inventory.json")
    for key, entry in entries.items():
        path = archive_path(job, key)
        if checked_now is not None and checked_now.get(key) == signature(path):
            continue
        if checksum(path) != entry["sha256"]:
            raise ValueError(f"Archive checksum mismatch: {key}")
    return {"verified_files": len(entries), "sha256": True}


def analysis_dir(job, entry):
    return job / "analysis" / f"v{VERSION}" / entry["sha256"]


def prepare_one(job, item):
    key, entry = item
    source = archive_path(job, key)
    if (
        signature(source) != entry["archive_stat"]
        and checksum(source) != entry["sha256"]
    ):
        raise ValueError(f"Archive changed: {key}")
    cache = analysis_dir(job, entry)
    info = cache / "probe.json"
    if info.exists():
        return key
    cache.mkdir(parents=True, exist_ok=True)
    probe = json.loads(
        command(
            "ffprobe",
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            source,
        )
    )
    audio = next((s for s in probe["streams"] if s["codec_type"] == "audio"), None)
    video = next(
        (
            s
            for s in probe["streams"]
            if s["codec_type"] == "video"
            and not s.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    if not video:
        raise ValueError(f"Video stream missing: {key}")

    def start(s):
        return float(s.get("start_time", 0))

    duration = float(video.get("duration") or probe["format"]["duration"])
    if not (duration > 0):
        raise ValueError(f"Invalid video duration: {key}")
    metadata = {
        "duration": duration,
        "video_start": start(video),
        "picture": picture_properties(video),
        "audio_offset": start(audio) - start(video) if audio else None,
        "audio_stream": audio["index"] if audio else None,
        "video_stream": video["index"],
        "channels": audio["channels"] if audio else 0,
        "codec": video["codec_name"],
    }
    if audio:
        # One full decode feeds sync, waveform meters and sample auditions.
        # Preserve channel differences; downmixing can cancel split lavs.
        tmp = cache / "audio.tmp"
        command(
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-i",
            source,
            "-map",
            f"0:{audio['index']}",
            "-vn",
            "-ar",
            RATE,
            "-c:a",
            "pcm_s16le",
            "-f",
            "s16le",
            tmp,
        )
        os.replace(tmp, cache / "audio.s16")
    save(info, metadata)
    return key


def prepare(job, workers):
    if workers < 1:
        raise ValueError("Worker count must be positive")
    entries = read(job / "inventory.json")
    unique = {}
    for key, row in entries.items():
        if Path(key).suffix.lower() in VIDEO:
            unique.setdefault(row["sha256"], (key, row))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(lambda item: prepare_one(job, item), unique.values()))
    return {
        "video_files": sum(Path(k).suffix.lower() in VIDEO for k in entries),
        "unique_payloads": len(unique),
    }


def audio_data(job, key, entries):
    import numpy as np

    cache = analysis_dir(job, entries[key])
    info = read(cache / "probe.json")
    if not info["channels"]:
        raise ValueError(f"No audio track: {key}")
    pcm = np.memmap(cache / "audio.s16", dtype="<i2", mode="r").reshape(
        -1, info["channels"]
    )
    return info, pcm
