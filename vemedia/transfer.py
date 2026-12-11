"""Content-verified, resumable transfers to an immutable Drive edition."""

import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

from .store import CHUNK, signature


def inventory(run, destination):
    listing = json.loads(
        run(
            "rclone",
            "lsjson",
            destination,
            "--recursive",
            "--hash-type",
            "SHA-256",
            "--hash-type",
            "MD5",
        )
    )
    rows = {}
    for row in listing:
        key = row["Path"]
        if key in rows:
            raise ValueError(f"Duplicate paths in remote folder: {key}")
        rows[key] = row
    return rows


def local_proof(path, expected, trusted_stat=None, need_md5=False):
    stamp = signature(path)
    md5 = None
    if stamp != trusted_stat or need_md5:
        sha = hashlib.sha256()
        other = hashlib.md5(usedforsecurity=False) if need_md5 else None
        with path.open("rb") as stream:
            while block := stream.read(CHUNK):
                sha.update(block)
                if other is not None:
                    other.update(block)
        if sha.hexdigest() != expected or signature(path) != stamp:
            raise ValueError(f"Local file changed: {path.name}")
        if other is not None:
            md5 = other.hexdigest()
    return stamp, md5


def verify_row(remote, key, row, path, sha, stamp, md5):
    if row.get("IsDir") or int(row["Size"]) != stamp[0] or not row.get("ID"):
        raise ValueError(f"Remote inventory differs or lacks a Drive file ID: {key}")
    hashes = {
        k.lower().replace("-", ""): v.lower()
        for k, v in (row.get("Hashes") or {}).items()
        if v
    }
    if "sha256" in hashes:
        match = hashes["sha256"] == sha
    elif "md5" in hashes:
        if md5 is None:
            _, md5 = local_proof(path, sha, need_md5=True)
        match = hashes["md5"] == md5
    else:
        with subprocess.Popen(
            ["rclone", "cat", remote + "/" + key], stdout=subprocess.PIPE
        ) as child:
            digest = hashlib.file_digest(child.stdout, "sha256").hexdigest()
            match = child.wait() == 0 and digest == sha
    if not match:
        raise ValueError(f"Remote hash differs: {key}")
    return "https://drive.google.com/file/d/" + row["ID"] + "/view"


def publish_group(
    run,
    base,
    group,
    root,
    paths,
    hashes,
    stamps,
    existing,
    scratch,
    previous_base=None,
    previous=None,
):
    """Return verified links and byte counts. Old content is never overwritten."""
    remote = base + "/" + group
    proofs, links, missing, server_copy = {}, {}, [], []
    for key, path in paths.items():
        if (
            not key
            or key.startswith("/")
            or "\\" in key
            or any(part in ("", ".", "..") for part in key.split("/"))
            or any(ord(c) < 32 for c in key)
        ):
            raise ValueError("Unsafe relative delivery filename")
        if path.resolve() != (
            root / key
        ).resolve() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("Delivery filename is outside the approved source")
        row = existing.get(group + "/" + key)
        stamp, md5 = local_proof(path, hashes[key], stamps.get(key))
        proofs[key] = stamp, md5
        if row is None:
            prior = (previous or {}).get(group + "/" + key, {})
            prior_sha = {
                k.lower().replace("-", ""): v
                for k, v in (prior.get("Hashes") or {}).items()
            }.get("sha256")
            if (
                previous_base
                and group != "00 START HERE"
                and prior.get("ID")
                and not prior.get("IsDir")
                and prior.get("Size") == stamp[0]
                and prior_sha
                and prior_sha.lower() == hashes[key]
            ):
                server_copy.append(key)
            else:
                missing.append(key)
        else:
            links[key] = verify_row(remote, key, row, path, hashes[key], stamp, md5)
    for source, selected in (
        (root, missing),
        (f"{previous_base}/{group}", server_copy),
    ):
        if not selected:
            continue
        with tempfile.NamedTemporaryFile(
            dir=scratch, mode="w", delete=False, encoding="utf-8", newline="\n"
        ) as stream:
            stream.write("\n".join(selected) + "\n")
            names = Path(stream.name)
        try:
            run(
                "rclone",
                "copy",
                source,
                remote,
                "--immutable",
                "--checksum",
                "--files-from-raw",
                str(names),
            )
        finally:
            names.unlink(missing_ok=True)
    if missing or server_copy:
        final = inventory(run, remote)
        for key, path in paths.items():
            if key not in final:
                raise ValueError(f"Missing after upload: {key}")
            links[key] = verify_row(
                remote, key, final[key], path, hashes[key], *proofs[key]
            )
    if any(signature(path) != proofs[key][0] for key, path in paths.items()):
        raise ValueError("Local file changed during delivery")
    submitted = sum(proofs[key][0][0] for key in missing)
    total = sum(stamp[0] for stamp, _ in proofs.values())
    copied = sum(proofs[key][0][0] for key in server_copy)
    return links, submitted, total - submitted - copied, copied
