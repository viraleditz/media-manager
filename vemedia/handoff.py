"""Produce editor-facing files and verify immutable delivery using the chosen rclone remote."""

import csv
import io
import os
import re
import shutil
import tempfile
import time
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
from .transfer import inventory as remote_inventory, publish_group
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


def exclusions_for(job, entries, supplied):
    cached = job / "Internal" / "editorial-exclusions.json"
    rows = (
        read(supplied)
        if supplied is not None
        else read(cached) if cached.exists() else []
    )
    if not isinstance(rows, list):
        raise ValueError("Editorial exclusions must be a list")
    for row in rows:
        key = row["source"]
        if (
            key not in entries
            or not isinstance(row.get("note"), str)
            or not row["note"].strip()
        ):
            raise ValueError(
                "Each exclusion needs a known source and a short editor instruction"
            )
        duration = read(analysis_dir(job, entries[key]) / "probe.json")["duration"]
        if not 0 <= row["start"] < row["end"] <= duration + 0.001:
            raise ValueError("Exclusion outside source")
    if supplied is not None:
        save(cached, rows)
    return rows


def handoff(job, review_path, issue_path=None, folder_url=None, exclusions_path=None):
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
    exclusions = exclusions_for(job, entries, exclusions_path)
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
                "owner": row.get("owner", ""),
                "deadline": row.get("deadline", ""),
                "in": timestamp(start),
                "out": timestamp(end),
                "status": (
                    "excluded"
                    if any(
                        r["source"] == k and max(start, r["start"]) < min(end, r["end"])
                        for r in exclusions
                    )
                    else (
                        "review exclusions"
                        if exclusions and row.get("exclusions_checked") is not True
                        else (
                            "hold"
                            if any(
                                r["source"] == k
                                and r["hold"]
                                and max(start, r["start"]) < min(end, r["end"])
                                for r in issues
                            )
                            else "cut"
                        )
                    )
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
            "owner",
            "deadline",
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
    rules = [
        f"{r['source']} {timestamp(r['start'])}–{timestamp(r['end'])} · {r['note']}"
        for r in exclusions
    ]
    if rules:
        team += ["Client exclusions · keep these out of every edit", *rules, ""]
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
        "Open 00 START HERE for the first cuts and checked media. Numbered folders follow filming order. Titles and ranks are suggestions. Honor assigned deadlines and client exclusions.",
        "First cuts",
    ]

    def assignment(row):
        return "".join(" · " + str(row[k]) for k in ("owner", "deadline") if row[k])

    for r in ready[:3]:
        team.append(
            f"{r['rank']}. {r['title']} · {r['source']} {r['in']}–{r['out']}. {r['assembly']}{assignment(r)}"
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
        "Folder numbers follow filming order. Choose your best cut and on-screen title. Keep the original filename in your edit notes. Check any assigned deadline first.",
        "",
        *(["## Client exclusions", "", *rules, ""] if rules else []),
        "## First cuts",
        "",
    ]
    for row in ready[:3]:
        lines.append(
            f"{row['rank']}. **{row['title']}** · {row['category']} · [{row['source']}]({quote('../'+row['use_this_file'])}) · {row['in']}–{row['out']} · {row['reason']} · {row['assembly']}{assignment(row)}"
        )
    if not ready:
        lines.append(
            "No ranked cuts supplied. Review footage and add editorial decisions."
        )
    lines += [
        "",
        "Open ranked-cuts.csv for every candidate, original filename, time range, assignment and assembly. For audio questions, send the media manager the filename and timecode.",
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


def deliver(job, remote, expected_email, reuse_from=None):
    started = time.monotonic()
    if (job / "delivery.json").exists():
        save(job / "delivery.json", {"verified": False, "destination": remote})
    plan = read(job / "handoff.json")
    require_ready(plan)
    if not re.fullmatch(r"[a-zA-Z0-9_-]+:[^\n\r]+", remote) or ".." in remote.partition(
        ":"
    )[2].split("/"):
        raise ValueError("Choose a remote name and an explicit shoot folder")
    import json
    import configparser
    import http.client

    name, _, folder = remote.partition(":")
    if any(part in ("", ".", "..") for part in folder.rstrip("/").split("/")):
        raise ValueError("Choose an explicit shoot folder below the remote root")
    if reuse_from:
        old_remote, sep, old_folder = reuse_from.rstrip("/").partition(":")
        if (
            not sep
            or old_remote != name
            or any(ord(c) < 32 for c in reuse_from)
            or any(part in ("", ".", "..") for part in old_folder.split("/"))
            or folder.rstrip("/") == old_folder
            or folder.rstrip("/").startswith(old_folder + "/")
            or old_folder.startswith(folder.rstrip("/") + "/")
        ):
            raise ValueError(
                "Choose a separate previous edition on the same team remote"
            )
        reuse_from = reuse_from.rstrip("/")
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

    base = remote.rstrip("/")
    remote_links = {}
    folder_link = None
    sources = {
        x["original"]: archive_path(job, x["original"]) for x in plan["inventory"]
    }
    command("rclone", "mkdir", base)
    existing = remote_inventory(command, base)
    previous = remote_inventory(command, reuse_from) if reuse_from else {}
    submitted = reused = copied = 0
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
        stamps = {}
        if group == "Originals":
            hashes = {k: r["sha256"] for k, r in actual_inventory.items()}
            stamps = {k: r.get("archive_stat") for k, r in actual_inventory.items()}
        elif group == "Editor copies":
            hashes = {
                r["file"].removeprefix("Editor copies/"): r["sha256"]
                for r in plan["renders"].values()
            }
        else:
            hashes = plan["guide_hashes"]
            if any(
                not p.resolve().is_relative_to(root.resolve())
                or checksum(p) != hashes[k]
                for k, p in rows.items()
            ):
                raise ValueError("Guide changed or is outside the guide folder")
        if group == "00 START HERE":
            folder = json.loads(command("rclone", "lsjson", base, "--stat"))
            if not folder.get("ID") or not folder.get("IsDir"):
                raise ValueError("Could not verify team folder")
            folder_link = "https://drive.google.com/drive/folders/" + folder["ID"]
            root = job / "verified-cloud-guide"
            for key, src in rows.items():
                target = root / key
                if not target.resolve().is_relative_to(root.resolve()):
                    raise ValueError("Cloud guide target is outside the guide folder")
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
            hashes = {k: checksum(path) for k, path in rows.items()}
        links, sent, matched, cloud_copy = publish_group(
            command,
            base,
            group,
            root,
            rows,
            hashes,
            stamps,
            existing,
            job,
            reuse_from,
            previous,
        )
        remote_links.update({group + "/" + k: url for k, url in links.items()})
        submitted += sent
        reused += matched
        copied += cloud_copy
    out = {
        "destination": remote,
        "url": folder_link,
        "guide_url": remote_links.get("00 START HERE/START HERE.md"),
        "originals": len(sources),
        "editor_copies": len(plan["renders"]),
        "guide_files": len(plan["guide_hashes"]),
        "bytes_submitted": submitted,
        "bytes_requested_from_previous_edition": copied,
        "bytes_already_verified": reused,
        "delivery_seconds": round(time.monotonic() - started, 3),
        "verified": True,
    }
    save(job / "delivery.json", out)
    return out
