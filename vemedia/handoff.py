"""Produce editor-facing files and verify immutable delivery using the chosen rclone remote."""

import csv
import io
import os
import re
import shutil
import tempfile
from pathlib import Path
from urllib.parse import quote
from .store import (
    analysis_dir,
    archive_path,
    checksum,
    command,
    read,
    save,
    signature,
    VIDEO,
)
from .issues import collect
from .audibility import require_current
from .repair import HANDOFF_POLICY, disposition, require_ready, update_review


def text_file(path, txt):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(txt, encoding="utf-8")


def cell(value):
    s = str(value)
    return "'" + s if s.lstrip().startswith(("=", "+", "-", "@")) else s


def timestamp(seconds):
    ms = round(float(seconds) * 1000)
    return f"{ms//3600000:02}:{ms//60000%60:02}:{ms//1000%60:02}.{ms%1000:03}"


def transcribe(job, model, executable):
    source = Path(model).expanduser().resolve(strict=True)
    model_hash = checksum(source)
    entries = read(job / "inventory.json")
    for k, row in entries.items():
        if Path(k).suffix.lower() not in VIDEO:
            continue
        cache = analysis_dir(job, row)
        info = read(cache / "probe.json")
        if not info["channels"]:
            continue
        path = cache / "transcript.json"
        if path.exists() and read(path).get("model") == model_hash:
            continue
        with tempfile.TemporaryDirectory(dir=cache) as temp:
            wav = Path(temp) / "audio.wav"
            out = Path(temp) / "speech"
            # ASR uses a full-band 16 kHz track, independently of sync's 8 kHz proxy.
            command(
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-i",
                archive_path(job, k),
                "-map",
                f"0:{info['audio_stream']}",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                wav,
            )
            command(executable, "-m", source, "-f", wav, "-oj", "-of", out)
            result = read(out.with_suffix(".json"))
            segments = [
                {
                    "start": r["offsets"]["from"] / 1000 + info["audio_offset"],
                    "end": r["offsets"]["to"] / 1000 + info["audio_offset"],
                    "text": r["text"].strip(),
                }
                for r in result["transcription"]
            ]
        save(path, {"model": model_hash, "segments": segments})


def handoff(job, review_path, issue_path=None, folder_url=None):
    # A failed rebuild must not leave an earlier delivery plan authorized.
    stage = job / "guide"
    previous = read(job / "handoff.json") if (job / "handoff.json").exists() else {}
    if stage.is_dir() and previous.get("ready", True) and previous:
        retired = job / "Internal" / "earlier-guides"
        retired.mkdir(parents=True, exist_ok=True)
        stage.rename(Path(tempfile.mkdtemp(dir=retired)) / "guide")
    save(job / "handoff.json", {"policy": HANDOFF_POLICY, "ready": False})
    block_text = "Handoff pending. The media manager is preparing the editor files."
    text_file(stage / "team-message.txt", block_text + "\n")
    text_file(stage / "START HERE.md", "# Handoff pending\n\n" + block_text + "\n")
    entries = read(job / "inventory.json")
    review = read(review_path) if review_path else []
    renders = (
        read(job / "active-edits.json") if (job / "active-edits.json").exists() else {}
    )
    require_current(renders)
    if folder_url and not re.fullmatch(r"https://[^\s]+", folder_url):
        raise ValueError("Use an HTTPS team folder link")
    issues = collect(
        job, entries, renders, update_review(job, entries, renders, issue_path, review)
    )
    open_repairs, issues = disposition(job, entries, renders, issues)
    if open_repairs:
        return {
            "ready": False,
            "open_repairs": len(open_repairs),
            "owner": "media manager",
            "repair_queue": "Internal/repair-queue.json",
        }
    stage.mkdir(parents=True, exist_ok=True)
    cuts = []
    inventory = []
    transcripts = {}
    for key, e in entries.items():
        editor = renders.get(key)
        original = archive_path(job, key)
        if (
            signature(original) != e["archive_stat"]
            and checksum(original) != e["sha256"]
        ):
            raise ValueError(f"Archived source changed before handoff: {key}")
        if editor and checksum(job / editor["file"]) != editor["sha256"]:
            raise ValueError(f"Editor copy changed: {key}")
        native = "Originals/" + key
        target = editor["file"] if editor else native
        transcript = analysis_dir(job, e) / "transcript.json"
        transcripts[key] = transcript if transcript.is_file() else None
        inventory.append(
            {
                "original": key,
                "original_sha256": e["sha256"],
                "use_this_file": target,
                "audio": (
                    "reviewed mic ranges; original outside them"
                    if editor
                    else "native audio/original"
                ),
                "transcript": "present" if transcript.is_file() else "unavailable",
            }
        )
    seen = set()
    for row in review:
        k = row["source"]
        start, end = row["start"], row["end"]
        rank = row["rank"]
        if k not in entries or type(rank) is not int or rank < 1 or rank in seen:
            raise ValueError("Invalid or repeated rank/source in editorial list")
        info = read(analysis_dir(job, entries[k]) / "probe.json")
        if not 0 <= start < end <= info["duration"] + 0.001:
            raise ValueError("Editorial timecode outside source")
        for name in ("title", "category", "reason", "assembly"):
            if not str(row.get(name, "")).strip():
                raise ValueError(f"Editorial decision needs {name}")
        seen.add(rank)
        cuts.append(
            {
                **{
                    k: row[k]
                    for k in (
                        "rank",
                        "category",
                        "title",
                        "source",
                        "assembly",
                        "reason",
                    )
                },
                "in": timestamp(start),
                "out": timestamp(end),
                "status": (
                    "hold"
                    if any(
                        r["source"] == k
                        and r["hold"]
                        and max(start, r["start"]) < min(end, r["end"])
                        for r in issues
                    )
                    else "cut"
                ),
                "use_this_file": next(
                    x["use_this_file"] for x in inventory if x["original"] == k
                ),
            }
        )
    cuts.sort(key=lambda row: row["rank"])

    def write_csv(name, rows, fields):
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: cell(row[k]) for k in fields})
        text_file(stage / name, buf.getvalue())

    write_csv(
        "originals.csv",
        inventory,
        ["original", "original_sha256", "use_this_file", "audio", "transcript"],
    )
    issue_rows = [
        {
            **r,
            "in": timestamp(r["start"]),
            "out": timestamp(r["end"]),
            "attempted": "Checked the recorded sources and verified the selected file.",
            "remaining": (
                r.get("unavailable_dialogue", "")
                if r["status"] == "unrecoverable"
                else ""
            ),
        }
        for r in issues
    ]
    write_csv(
        "audio-issues.csv",
        issue_rows,
        [
            "severity",
            "status",
            "hold",
            "source",
            "in",
            "out",
            "type",
            "attempted",
            "remaining",
            "editor_action",
            "evidence",
        ],
    )
    mic_map = []
    for item in inventory:
        k = item["original"]
        if Path(k).suffix.lower() not in VIDEO:
            continue
        meta = read(analysis_dir(job, entries[k]) / "probe.json")
        editor = renders.get(k)
        ranges = (
            editor["segments"]
            if editor
            else [
                {
                    "source": k,
                    "start": 0.0,
                    "end": meta["duration"],
                    "ratio": 1.0,
                    "shift": 0.0,
                    "channel": None,
                    "gain": 0.0,
                }
            ]
        )
        for r in ranges:
            mic_map.append(
                {
                    "picture": k,
                    "in": timestamp(r["start"]),
                    "out": timestamp(r["end"]),
                    "audible_source": r["source"],
                    "audio_in": timestamp(max(0, r["start"] * r["ratio"] + r["shift"])),
                    "channel": (
                        "source layout" if r["channel"] is None else r["channel"]
                    ),
                    "gain_db": r["gain"],
                    "denoise_db": r.get("denoise_db", 0),
                    "basis": r.get("basis", "native fallback"),
                    "true_peak_dbfs": (
                        editor["levels"]["true_peak_dbfs"] if editor else ""
                    ),
                    "loudness_lufs": (
                        editor["levels"]["integrated_lufs"] if editor else ""
                    ),
                }
            )
    write_csv(
        "audio-map.csv",
        mic_map,
        [
            "picture",
            "in",
            "out",
            "audible_source",
            "audio_in",
            "channel",
            "gain_db",
            "denoise_db",
            "basis",
            "true_peak_dbfs",
            "loudness_lufs",
        ],
    )
    write_csv(
        "ranked-cuts.csv",
        cuts,
        [
            "rank",
            "status",
            "category",
            "title",
            "source",
            "in",
            "out",
            "use_this_file",
            "assembly",
            "reason",
        ],
    )
    pending = [r for r in issue_rows if r["status"] == "unrecoverable"]
    ready = [r for r in cuts if r["status"] == "cut"]
    team = [
        "Editor handoff",
        folder_url or "Add the verified team folder link before sending.",
        "",
    ]
    if pending:
        team.append("Unavailable dialogue and prepared edit decisions")
        for r in pending:
            team.append(
                f"{r['severity'].upper()} HOLD {r['source']} {r['in']}–{r['out']} · {r['editor_action']}"
            )
    else:
        team.append("No unavailable dialogue reported.")
    team += [
        "",
        "Open 00 START HERE. Use originals.csv for the editor copy and audio-map.csv for the mic on each span.",
        "First cuts",
    ]
    for r in ready[:3]:
        team.append(
            f"{r['rank']}. {r['title']} · {r['source']} {r['in']}–{r['out']}. {r['assembly']}"
        )
    if not ready:
        team.append("No approved ranked cuts are available.")
    text_file(stage / "team-message.txt", "\n".join(team) + "\n")
    lines = [
        "# Editor handoff",
        "",
        f"{len(entries)} original files. {len(renders)} full-length editor copies with reviewed mic decisions.",
        "",
        "Open the source link for each ranked cut or use the use_this_file column in originals.csv. Ranges outside approved overlaps retain the camera audio.",
        f"{len(pending)} timecoded dialogue holds. Read audio-issues.csv for the prepared edit decisions. Held lines are excluded from the first cuts.",
        "",
        "## First cuts",
        "",
    ]
    for row in ready:
        lines.append(
            f"{row['rank']}. **{row['title']}** · {row['category']} · [{row['source']}]({quote('../'+row['use_this_file'])}) · {row['in']}–{row['out']} · {row['reason']} · {row['assembly']}"
        )
    if not ready:
        lines.append(
            "No ranked cuts supplied. Review footage and add editorial decisions."
        )
    lines += [
        "",
        "## Transcript coverage",
        "",
        f"{sum(v is not None for v in transcripts.values())} timestamped transcripts. Open originals.csv for per-file status.",
    ]
    for key, path in transcripts.items():
        if path:
            seg = read(path)["segments"]
            text_file(
                stage / "Transcripts" / (key + ".txt"),
                "\n".join(
                    f"{timestamp(max(0,s['start']))}–{timestamp(max(0,s['end']))} {s['text']}"
                    for s in seg
                )
                or "[No speech detected]",
            )
    text_file(stage / "START HERE.md", "\n".join(lines) + "\n")
    plan = {
        "policy": HANDOFF_POLICY,
        "ready": True,
        "inventory": inventory,
        "renders": renders,
        "guide_hashes": {
            f.relative_to(stage).as_posix(): checksum(f)
            for f in stage.rglob("*")
            if f.is_file()
        },
    }
    save(job / "handoff.json", plan)
    return {
        "ready": True,
        "originals": len(inventory),
        "editor_copies": len(renders),
        "cuts": len(cuts),
        "held_cuts": len(cuts) - len(ready),
        "audio_issues": len(issue_rows),
        "transcripts": sum(v is not None for v in transcripts.values()),
    }


def deliver(job, remote, expected_email):
    plan = read(job / "handoff.json")
    require_ready(plan)
    if not re.fullmatch(r"[a-zA-Z0-9_-]+:[^\n\r]+", remote) or ".." in remote.partition(
        ":"
    )[2].split("/"):
        raise ValueError("Choose a remote name and an explicit shoot folder")
    import json
    import configparser
    import http.client

    name = remote.split(":")[0]
    command("rclone", "about", name + ":", "--json")
    # rclone Drive lacks UserInfo; verify the same remote against Google's about API.
    # Keep its access token in memory and never put it in a URL, log or subprocess argv.
    cfg = configparser.ConfigParser(interpolation=None)
    try:
        cfg.read_string(command("rclone", "config", "show", name).decode())
        backend = cfg[name].get("type")
        token = (
            json.loads(cfg[name]["token"])["access_token"]
            if backend == "drive"
            else None
        )
    except (configparser.Error, KeyError, ValueError, UnicodeError):
        raise ValueError(
            "Could not validate the signed-in Drive remote. Check rclone on the runner."
        ) from None
    if not token:
        raise ValueError("This publisher requires an authenticated Google Drive remote")
    conn = http.client.HTTPSConnection("www.googleapis.com", timeout=30)
    try:
        conn.request(
            "GET",
            "/drive/v3/about?fields=user(emailAddress)",
            headers={"Authorization": "Bearer " + token},
        )
        resp = conn.getresponse()
        if resp.status != 200:
            raise ValueError(f"Google identity check failed (HTTP {resp.status}).")
        account = json.load(resp)["user"]["emailAddress"]
    finally:
        conn.close()
    if account.casefold() != expected_email.casefold() or "@" not in expected_email:
        raise ValueError("Remote identity did not match the requested team account")
    require_current(plan["renders"])
    actual_renders = (
        read(job / "active-edits.json") if (job / "active-edits.json").exists() else {}
    )
    if plan["renders"] != actual_renders:
        raise ValueError(
            "Editor selections changed. Rebuild the handoff before delivery."
        )
    actual_inventory = read(job / "inventory.json")
    if {k: r["sha256"] for k, r in actual_inventory.items()} != {
        r["original"]: r["original_sha256"] for r in plan["inventory"]
    }:
        raise ValueError(
            "Original inventory changed. Rebuild the handoff before delivery."
        )

    def send(src, dst, files=None):
        args = []
        if files:
            args = ["--files-from-raw", str(files)]
        command("rclone", "copy", src, dst, "--immutable", *args)
        command("rclone", "check", src, dst, "--one-way", *args)

    def verify_remote_hashes(dst, expected):
        # rclone check can use size alone on providers with no common hash. In that
        # case explicitly read the remote bytes back before declaring completion.
        listing = json.loads(
            command("rclone", "lsjson", dst, "--recursive", "--files-only", "--hash")
        )
        by_key = {x["Path"]: x for x in listing}
        if len(by_key) != len(listing):
            raise ValueError(
                "Duplicate paths in remote folder; use a unique shoot destination"
            )
        for key in expected:
            row = by_key.get(key)
            if not row or int(row["Size"]) != expected[key].stat().st_size:
                raise ValueError(f"Remote inventory differs: {key}")
            algos = {
                a.lower().replace("-", ""): d
                for a, d in (row.get("Hashes") or {}).items()
                if d
            }
            algo = next((a for a in ("sha256", "sha1", "md5") if a in algos), None)
            if algo:
                import hashlib

                with expected[key].open("rb") as f:
                    local = hashlib.file_digest(f, algo).hexdigest()
                if local.lower() != algos[algo].lower():
                    raise ValueError(f"Remote hash differs: {key}")
            else:
                # Incremental per-file download avoids buffering a complete recording.
                import subprocess, hashlib

                with subprocess.Popen(
                    ["rclone", "cat", dst.rstrip("/") + "/" + key],
                    stdout=subprocess.PIPE,
                ) as sub:
                    h = hashlib.file_digest(sub.stdout, "sha256").hexdigest()
                    if sub.wait() or h != checksum(expected[key]):
                        raise ValueError(f"Remote byte verification failed: {key}")
        if any(not by_key[k].get("ID") for k in expected):
            raise ValueError("Drive readback did not return file IDs")
        return {
            k: "https://drive.google.com/file/d/" + by_key[k]["ID"] + "/view"
            for k in expected
        }

    base = remote.rstrip("/")
    remote_links = {}
    folder_link = None
    sources = {
        x["original"]: archive_path(job, x["original"]) for x in plan["inventory"]
    }
    if any(
        checksum(sources[x["original"]]) != x["original_sha256"]
        for x in plan["inventory"]
    ):
        raise ValueError("Archive changed since handoff")
    for group, root, rows in [
        ("Originals", job / "Originals", sources),
        (
            "Editor copies",
            job / "Editor copies",
            {
                r["file"].removeprefix("Editor copies/"): job / r["file"]
                for r in plan["renders"].values()
            },
        ),
        (
            "00 START HERE",
            job / "guide",
            {k: job / "guide" / k for k in plan["guide_hashes"]},
        ),
    ]:
        if not rows:
            continue
        if group == "Editor copies" and any(
            checksum(job / r["file"]) != r["sha256"] for r in plan["renders"].values()
        ):
            raise ValueError("Editor copy changed")
        if group == "00 START HERE" and any(
            checksum(p) != plan["guide_hashes"][k] for k, p in rows.items()
        ):
            raise ValueError("Guide changed")
        if group == "00 START HERE":
            folder = json.loads(command("rclone", "lsjson", base, "--stat"))
            if not folder.get("ID") or not folder.get("IsDir"):
                raise ValueError("Could not verify team folder")
            folder_link = "https://drive.google.com/drive/folders/" + folder["ID"]
            root = job / "verified-cloud-guide"
            for key, src in rows.items():
                target = root / key
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, target)
            guide = (root / "START HERE.md").read_text()
            for key, url in remote_links.items():
                guide = guide.replace("](" + quote("../" + key) + ")", "](" + url + ")")
            text_file(root / "START HERE.md", guide)
            message = (root / "team-message.txt").read_text().splitlines()
            message[1] = folder_link
            text_file(root / "team-message.txt", "\n".join(message) + "\n")
            rows = {key: root / key for key in rows}
        if any("\n" in k or "\r" in k for k in rows):
            raise ValueError("Line breaks in source filenames need manual delivery")
        with tempfile.NamedTemporaryFile(
            dir=job, mode="w", delete=False, encoding="utf-8"
        ) as f:
            f.write("\n".join(rows) + "\n")
            names = Path(f.name)
        try:
            dst = base + "/" + group
            send(root, dst, names)
            remote_links.update(
                {
                    group + "/" + k: url
                    for k, url in verify_remote_hashes(dst, rows).items()
                }
            )
        finally:
            names.unlink(missing_ok=True)
    out = {
        "destination": remote,
        "url": folder_link,
        "guide_url": remote_links.get("00 START HERE/START HERE.md"),
        "originals": len(sources),
        "editor_copies": len(plan["renders"]),
        "guide_files": len(plan["guide_hashes"]),
        "verified": True,
    }
    save(job / "delivery.json", out)
    return out
