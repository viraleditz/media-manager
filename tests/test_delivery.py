"""Exercise identity, data integrity and team links without using cloud storage."""

import hashlib
import io
import json
import shutil
import tempfile
import unittest
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vemedia.handoff import deliver
from vemedia.repair import HANDOFF_POLICY
from vemedia.store import checksum, save


class Delivery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.job = self.root / "job"
        self.remote = self.root / "mock"
        self.source = self.job / "Originals" / "A" / "clip.mov"
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(b"original fixture bytes")
        save(
            self.job / "inventory.json",
            {"A/clip.mov": {"sha256": checksum(self.source)}},
        )
        guide = self.job / "guide"
        guide.mkdir()
        (guide / "START HERE.md").write_text("[clip](../Originals/A/clip.mov)")
        (guide / "team-message.txt").write_text(
            "Handoff\nFolder needed\nUse the editor guide."
        )
        save(
            self.job / "handoff.json",
            {
                "ready": True,
                "policy": HANDOFF_POLICY,
                "inventory": [
                    {"original": "A/clip.mov", "original_sha256": checksum(self.source)}
                ],
                "renders": {},
                "guide_hashes": {p.name: checksum(p) for p in guide.iterdir()},
            },
        )
        self.bad = False
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def command(self, tool, verb, *args):
        self.calls.append(verb)
        if verb == "about":
            return b"{}"
        if verb == "config":
            return b'[team]\ntype = drive\ntoken = {"access_token":"fixture"}'

        def local(remote):
            return self.remote / remote.partition(":")[2]

        if verb == "copy":
            src = Path(args[0])
            dst = local(args[1])
            files = Path(args[-1]).read_text().splitlines()
            for name in files:
                (dst / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src / name, dst / name)
            return b""
        if verb == "check":
            return b""
        if verb == "lsjson":
            path = local(args[0])
            if "--stat" in args:
                return b'{"IsDir":true,"ID":"fixtureFolder"}'
            rows = []
            for f in path.rglob("*"):
                if f.is_file():
                    md5 = hashlib.md5(f.read_bytes()).hexdigest()
                    rows.append(
                        {
                            "Path": f.relative_to(path).as_posix(),
                            "Hashes": {"md5": "mismatch" if self.bad else md5},
                            "Size": f.stat().st_size,
                            "ID": md5,
                        }
                    )
            return json.dumps(rows).encode()
        raise AssertionError(verb)

    def run_delivery(self, email="editors@example.org"):
        with patch("vemedia.handoff.command", side_effect=self.command), patch(
            "http.client.HTTPSConnection"
        ) as connection:
            response = io.BytesIO(b'{"user":{"emailAddress":"editors@example.org"}}')
            response.status = 200
            connection.return_value.getresponse.return_value = response
            return deliver(self.job, "team:sample", email)

    def test_published_ids_and_guide(self):
        done = self.run_delivery()
        self.assertTrue(done["verified"])
        self.assertIn("fixtureFolder", done["url"])
        guide = (self.remote / "sample" / "00 START HERE" / "START HERE.md").read_text()
        self.assertIn("https://drive.google.com/file/d/", guide)
        self.assertNotIn("../Originals/", guide)
        team = (
            self.remote / "sample" / "00 START HERE" / "team-message.txt"
        ).read_text()
        self.assertIn(done["url"], team)

    def test_wrong_account_or_remote_corruption(self):
        with self.assertRaisesRegex(ValueError, "identity"):
            self.run_delivery("other@example.org")
        self.assertNotIn("copy", self.calls)
        self.bad = True
        with self.assertRaisesRegex(ValueError, "Remote hash differs"):
            self.run_delivery()
        self.assertFalse((self.job / "delivery.json").exists())
