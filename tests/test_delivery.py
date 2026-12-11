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
        self.hash_mode = "sha256"
        self.calls = []
        self.copies = []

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

        if verb == "mkdir":
            local(args[0]).mkdir(parents=True, exist_ok=True)
            return b""
        if verb == "copy":
            src = local(args[0]) if str(args[0]).startswith("team:") else Path(args[0])
            dst = local(args[1])
            files = Path(args[-1]).read_text().splitlines()
            self.copies.append((str(args[0]), files))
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
                            "Hashes": (
                                {"md5": "mismatch" if self.bad else md5}
                                if self.bad
                                else (
                                    {"md5": md5}
                                    if self.hash_mode == "md5"
                                    else (
                                        {}
                                        if self.hash_mode == "none"
                                        else {"sha256": checksum(f)}
                                    )
                                )
                            ),
                            "Size": f.stat().st_size,
                            "ID": md5,
                        }
                    )
            return json.dumps(rows).encode()
        raise AssertionError(verb)

    def run_delivery(self, email="editors@example.org", folder="sample", prior=None):
        with patch("vemedia.handoff.command", side_effect=self.command), patch(
            "http.client.HTTPSConnection"
        ) as connection:
            response = io.BytesIO(b'{"user":{"emailAddress":"editors@example.org"}}')
            response.status = 200
            connection.return_value.getresponse.return_value = response
            return deliver(self.job, "team:" + folder, email, prior)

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

    def test_md5_and_full_readback_fallback(self):
        self.hash_mode = "md5"
        self.assertTrue(self.run_delivery()["verified"])
        self.hash_mode = "none"
        from subprocess import Popen

        def readback(argv, **kwargs):
            local = self.remote / argv[-1].partition(":")[2]
            return Popen(
                [
                    sys.executable,
                    "-c",
                    "import sys;sys.stdout.buffer.write(open(sys.argv[1],'rb').read())",
                    str(local),
                ],
                **kwargs
            )

        with patch("vemedia.transfer.subprocess.Popen", side_effect=readback):
            self.assertTrue(self.run_delivery()["verified"])

    def test_duplicate_provider_names_fail_closed(self):
        from vemedia.transfer import inventory

        row = {"Path": "same", "ID": "one"}
        with self.assertRaisesRegex(ValueError, "Duplicate paths"):
            inventory(
                lambda *_: json.dumps([row, {**row, "ID": "two"}]).encode(),
                "team:edition",
            )

    def test_retry_and_partial_resume(self):
        first = self.run_delivery()
        self.copies.clear()
        again = self.run_delivery()
        self.assertEqual(again["bytes_submitted"], 0)
        self.assertEqual(again["bytes_already_verified"], first["bytes_submitted"])
        self.assertEqual(self.copies, [])
        (self.remote / "sample/00 START HERE/team-message.txt").unlink()
        self.run_delivery()
        self.assertEqual([files for _, files in self.copies], [["team-message.txt"]])

    def test_revision_copies_only_matched_media_and_keeps_current_guide(self):
        self.run_delivery()
        self.copies.clear()
        next_proof = self.run_delivery(folder="v2", prior="team:sample")
        self.assertEqual(
            next_proof["bytes_requested_from_previous_edition"],
            self.source.stat().st_size,
        )
        self.assertIn(("team:sample/Originals", ["A/clip.mov"]), self.copies)
        (self.remote / "sample/Originals/A/clip.mov").write_bytes(b"stale file")
        self.copies.clear()
        fresh = self.run_delivery(folder="v3", prior="team:sample")
        self.assertEqual(fresh["bytes_requested_from_previous_edition"], 0)
        self.assertEqual(
            (self.remote / "v3/Originals/A/clip.mov").read_bytes(),
            self.source.read_bytes(),
        )
        with self.assertRaisesRegex(ValueError, "same team remote"):
            self.run_delivery(prior="other:folder")

    def test_corrupt_previous_success_revokes_receipt(self):
        self.run_delivery()
        self.bad = True
        with self.assertRaisesRegex(ValueError, "Remote hash differs"):
            self.run_delivery()
        self.assertFalse(
            json.loads((self.job / "delivery.json").read_text())["verified"]
        )

    def test_wrong_account_or_remote_corruption(self):
        with self.assertRaisesRegex(ValueError, "identity"):
            self.run_delivery("other@example.org")
        self.assertNotIn("copy", self.calls)
        self.bad = True
        with self.assertRaisesRegex(ValueError, "Remote hash differs"):
            self.run_delivery()
        self.assertFalse((self.job / "delivery.json").exists())
