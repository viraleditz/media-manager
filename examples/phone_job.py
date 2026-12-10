"""Preconfigure an operator-owned request on a workstation; invoke it from iPhone Shortcuts over SSH."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from media import main, parser
from vemedia.store import read


def run(file, action):
    conf = read(file)
    job = Path(conf["job"]).expanduser().resolve()
    if action == "status":
        counts = {}
        for name in ("inventory", "active-edits", "delivery"):
            path = job / (name + ".json")
            if path.exists():
                v = read(path)
                counts[name] = v if name == "delivery" else len(v)
        return counts
    if action == "prepare":
        steps = [
            [
                "ingest",
                *(
                    name + "=" + str(Path(folder).expanduser().resolve())
                    for name, folder in conf["sources"].items()
                ),
            ],
            ["verify"],
            ["prepare", "--jobs", str(conf.get("workers", 2))],
        ]
    else:
        raise ValueError("Use prepare or status")
    return [main(parser().parse_args(["--job", str(job), *step])) for step in steps]


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("config", type=Path)
    p.add_argument("action", choices=["prepare", "status"])
    a = p.parse_args()
    print(json.dumps(run(a.config, a.action), indent=2))
