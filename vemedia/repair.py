"""Private repair decisions and the editor release gate."""

from pathlib import Path
import re
from .store import VIDEO, analysis_dir, read, save
from .issues import validate_manual

HANDOFF_POLICY = "manager-repaired-1"
OPEN = {"improved", "unresolved", "review"}


def candidate_flags(rows):
    for row in rows:
        fields = " ".join(
            str(row.get(k, ""))
            for k in ("status", "audio_status", "audio_action", "editor_action")
        )
        work = re.search(
            r"\b(review|pending|attempt repair|needs? repair|unresolved|denoise|noise reduction|test plugins?|choose (a |the )?mic)\b",
            fields,
            re.I,
        )
        work = work or re.search(
            r"\b(attempt repair|needs? audio repair|test plugins?|apply noise reduction|choose (a |the )?microphone)\b",
            str(row.get("assembly", "")),
            re.I,
        )
        if work:
            yield {
                "source": row["source"],
                "start": row["start"],
                "end": row["end"],
                "severity": "high",
                "type": "editorial audio flag",
                "status": "review",
                "attempted": "Imported the editorial review flag.",
                "remaining": work.group(0),
                "manager_action": "Repair and verify this original interval, then record a checked audio disposition.",
            }


def update_review(job, entries, renders, incoming, editorial):
    """An omitted issue is still open; operators resolve it with the same identity."""
    path = job / "Internal" / "listening-review.json"
    previous = read(path) if path.exists() else []
    merged = {}
    fresh = (read(incoming) if incoming else []) + list(candidate_flags(editorial))
    for item in fresh:
        if (
            item["source"] not in entries
            or Path(item["source"]).suffix.lower() not in VIDEO
        ):
            raise ValueError("Audio issue needs a video source")
        validate_manual(job, entries, renders, item["source"], item)
    for item in previous + fresh:
        identity = (item["source"], item["type"], item["start"], item["end"])
        merged[identity] = item
    save(path, list(merged.values()))
    return list(merged.values())


def artifact_hash(entries, renders, source):
    return renders.get(source, entries[source])["sha256"]


def hold_action(job, entries, renders, row, all_issues):
    """Require a reviewed editorial decision for this exact unrecoverable line."""
    key = row["source"]
    if (
        not isinstance(row.get("unavailable_dialogue"), str)
        or not row["unavailable_dialogue"].strip()
    ):
        raise ValueError(
            "Identify the unrecoverable words, clause or gap in unavailable_dialogue"
        )
    if row.get("checked_output_sha256") != artifact_hash(entries, renders, key):
        raise ValueError(
            f"Listen to the active file for {key} and record its checked_output_sha256"
        )
    checks = row.get("source_checks", {})
    if (
        not isinstance(checks, dict)
        or key not in checks
        or any(
            k not in entries or not isinstance(v, str) or not v.strip()
            for k, v in checks.items()
        )
    ):
        raise ValueError(
            "Document the actual source/channel comparison in source_checks"
        )
    for path in (job / "matches").glob("*.json"):
        m = read(path)
        if not m.get("verified") or key not in (m["a"], m["b"]):
            continue
        start, end = m["start"], m["end"]
        if key == m["b"]:
            start, end = start * m["rate"] + m["offset"], end * m["rate"] + m["offset"]
        if (
            max(start, row["start"]) < min(end, row["end"])
            and not {m["a"], m["b"]} <= checks.keys()
        ):
            raise ValueError("Listen to both verified camera recordings for this hold")
    fallback = row.get("fallback") or {}
    kind = fallback.get("kind")
    if kind == "pickup":
        prompt = fallback.get("line")
        reason = fallback.get("why_no_clean_edit")
        if (
            not isinstance(prompt, str)
            or not prompt.strip()
            or not isinstance(reason, str)
            or not reason.strip()
        ):
            raise ValueError(
                "A pickup needs the exact line and why no alternate or clean cut works"
            )
        return "Pickup required. Record: " + prompt.strip()
    if kind not in ("alternate", "clean_cut"):
        raise ValueError("Prepare a fallback of kind alternate, clean_cut or pickup")
    source = fallback.get("source")
    if source not in entries or Path(source).suffix.lower() not in VIDEO:
        raise ValueError("Prepared replacement needs an existing recording")
    if kind == "alternate" and source == key:
        raise ValueError(
            "Use a distinct alternate recording, or mark the exact good interval as a clean_cut"
        )
    info = read(analysis_dir(job, entries[source]) / "probe.json")
    start, end = fallback.get("start"), fallback.get("end")
    if (
        type(start) not in (int, float)
        or type(end) not in (int, float)
        or not 0 <= start < end <= info["duration"] + 0.001
    ):
        raise ValueError(
            "Prepared replacement needs exact in/out times inside its source"
        )
    if fallback.get("checked_output_sha256") != artifact_hash(entries, renders, source):
        raise ValueError(
            "Listen to the prepared replacement and record its current checksum"
        )
    if any(
        x["status"] in OPEN | {"unrecoverable"}
        and x["source"] == source
        and max(x["start"], start) < min(x["end"], end)
        for x in all_issues
    ):
        raise ValueError(
            "Prepared replacement intersects an open defect or another hold"
        )
    label = "Use alternate" if kind == "alternate" else "Use clean cut"
    return f"{label} {source} from {start:.3f}s to {end:.3f}s."


def disposition(job, entries, renders, issues):
    pending = []
    cleared = []
    heard = set(renders)
    for row in issues:
        status = row["status"]
        if status == "checked":
            heard.add(row["source"])
        elif status in OPEN:
            pending.append(row)
        elif status == "unrecoverable":
            try:
                action = hold_action(job, entries, renders, row, issues)
                cleared.append({**row, "hold": True, "editor_action": action})
            except ValueError as exc:
                pending.append({**row, "manager_action": str(exc)})
        else:
            cleared.append(
                {**row, "hold": False, "editor_action": "Use the listed editor file."}
            )
    private = job / "Internal"
    for key in sorted(entries.keys() - heard):
        if Path(key).suffix.lower() in VIDEO:
            pending.append(
                {
                    "type": "native audio check",
                    "source": key,
                    "manager_action": "Listen to the complete native recording, fix any defects and log a full-range checked native audio record with the archive checksum.",
                }
            )
    state = private / "render-state.json"
    if state.exists() and read(state)["state"] != "checked":
        pending.append(
            {
                "type": "requested render incomplete",
                "manager_action": "Resolve the render error and verify the complete edition before rebuilding the guide.",
            }
        )
    save(
        private / "repair-queue.json",
        [
            {
                **r,
                "owner": "media manager",
                "manager_action": r.get("manager_action")
                or "Compare the original channels, align the best source, adjust gain or denoise where appropriate, and verify the decoded result.",
            }
            for r in pending
        ],
    )
    save(private / "repair-evidence.json", issues)
    return pending, cleared


def require_ready(plan):
    if plan.get("policy") != HANDOFF_POLICY or plan.get("ready") is not True:
        raise ValueError(
            "Handoff blocked. Resolve the private repair queue, then rebuild the guide before delivery."
        )
