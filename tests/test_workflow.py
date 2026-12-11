import argparse
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from media import main, parser
from examples.demo import make
from vemedia.store import checksum, read, save
from vemedia.sync import align


class Workflow(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.src = self.root / "src"
        self.job = self.root / "job"
        self.review = make(self.src)
        self.run_tool("ingest", f'A={self.src/"A"}', f'B={self.src/"B"}')
        self.run_tool("prepare")

    def tearDown(self):
        self.temp.cleanup()

    def run_tool(self, *args):
        return main(parser().parse_args(["--job", str(self.job), *args]))

    def test_start_reuses_only_this_invocations_archive_readback(self):
        from unittest.mock import patch

        job2 = self.root / "new-job"
        src = f'A={self.src/"A"}'
        with patch("vemedia.store.checksum", wraps=checksum) as hashing:
            main(parser().parse_args(["--job", str(job2), "start", src]))
            self.assertTrue(
                any(".ingest-" in str(c.args[0]) for c in hashing.call_args_list)
            )
            archived = (job2 / "Originals/A/take0.mov").resolve()
            self.assertNotIn(archived, [c.args[0] for c in hashing.call_args_list])
            hashing.reset_mock()
            main(parser().parse_args(["--job", str(job2), "start", src]))
            self.assertIn(archived, [c.args[0] for c in hashing.call_args_list])

    def test_full_pipeline(self):
        self.assertEqual(self.run_tool("verify")["verified_files"], 2)
        d = self.run_tool("match", "A/take0.mov", "B/take0.mov", "--range-seconds", "5")
        decision = Path(d["decision"])
        data = read(decision)
        self.assertTrue(d["verified"])
        self.assertAlmostEqual(data["match"]["offset"], -0.35, places=2)
        self.assertGreaterEqual(len(data["match"]["anchors"]), 3)
        self.assertTrue(
            self.run_tool("audition", str(decision), "--start", "2")[
                "synchronized_auditions"
            ]
        )
        # The demo created this switch; real microphone choices require listening.
        for n, row in enumerate(data["ranges"]):
            row.update(
                use="a" if n == 0 else "b",
                channel=0,
                listening_note="Known synthetic source changes by interval.",
            )
        save(decision, data)
        result = self.run_tool("render", str(decision), "--jobs", "2")
        self.assertEqual(result["verified_editor_copies"], 2)
        self.assertGreaterEqual(result["audio_check_windows"], 4)
        self.assertEqual(self.run_tool("render", str(decision)), result)
        ref = self.root / "review.json"
        save(ref, [self.review])
        self.assertEqual(self.run_tool("handoff", "--review", str(ref))["cuts"], 1)
        self.assertIn(
            "A/take0.mov", (self.job / "guide" / "ranked-cuts.csv").read_text()
        )
        for k, e in read(self.job / "inventory.json").items():
            self.assertEqual(checksum(self.src / k), e["sha256"])

    def test_unrelated_and_unapproved(self):
        make(self.src, 1)
        self.run_tool("ingest", f'A={self.src/"A"}', f'B={self.src/"B"}')
        self.run_tool("prepare")
        self.assertFalse(align(self.job, "A/take0.mov", "B/take1.mov")["verified"])
        d = self.run_tool("match", "A/take0.mov", "B/take0.mov")
        with self.assertRaisesRegex(ValueError, "No reviewed mic"):
            self.run_tool("render", d["decision"])
        path = Path(d["decision"])
        data = read(path)
        data["match"]["offset"] += 2.0
        save(path, data)
        with self.assertRaisesRegex(ValueError, "unchanged measured match"):
            self.run_tool("render", str(path))

    def test_changed_source_and_corrupt_archive(self):
        p = self.src / "A" / "take0.mov"
        with p.open("ab") as f:
            f.write(b"changed")
        with self.assertRaisesRegex(ValueError, "Source changed"):
            self.run_tool("ingest", f'A={self.src/"A"}')
        with (self.job / "Originals" / "B" / "take0.mov").open("ab") as f:
            f.write(b"broken")
        with self.assertRaisesRegex(ValueError, "Archive checksum mismatch"):
            self.run_tool("verify")

    def test_repaired_and_unresolved_editor_issue_handoff(self):
        from vemedia.store import command

        d = self.run_tool("match", "A/take0.mov", "B/take0.mov")
        decision = Path(d["decision"])
        data = read(decision)
        for row in data["ranges"]:
            row.update(use="a", channel=0, listening_note="A is clean on both checks.")
        save(decision, data)
        self.run_tool("render", str(decision))
        sha = read(self.job / "active-edits.json")["B/take0.mov"]["sha256"]
        issues = [
            {
                "source": "B/take0.mov",
                "start": 2.0,
                "end": 4.0,
                "type": "background voices",
                "severity": "medium",
                "status": "repaired",
                "attempted": "Used the verified A mic on B.",
                "remaining": "None audible.",
                "editor_action": "Use the editor copy.",
                "checked_output_sha256": sha,
            },
            {
                "source": "A/take0.mov",
                "start": 2.0,
                "end": 6.0,
                "type": "overlapping voices",
                "severity": "critical",
                "status": "unrecoverable",
                "unavailable_dialogue": "Final word of the answer.",
                "attempted": "Compared both mics.",
                "remaining": "Required line unintelligible.",
                "editor_action": "Hold this line or select another take.",
                "hold": True,
                "source_checks": {
                    "A/take0.mov": "Both channels are masked.",
                    "B/take0.mov": "Alternate contains the same overlap.",
                },
                "checked_output_sha256": read(self.job / "active-edits.json")[
                    "A/take0.mov"
                ]["sha256"],
                "fallback": {
                    "kind": "pickup",
                    "line": "Record the last word of the answer.",
                    "why_no_clean_edit": "No clear take and the sentence needs that word.",
                },
            },
        ]
        problem = self.root / "issues.json"
        save(problem, issues)
        ref = self.root / "review.json"
        save(ref, [self.review])
        result = self.run_tool(
            "handoff",
            "--review",
            str(ref),
            "--issues",
            str(problem),
            "--folder-url",
            "https://example.org/demo",
        )
        self.assertEqual(result["held_cuts"], 1)
        msg = (self.job / "guide" / "team-message.txt").read_text()
        self.assertIn("CRITICAL HOLD A/take0.mov", msg)
        self.assertNotIn(self.review["title"], msg)
        report = (self.job / "guide" / "audio-issues.csv").read_text()
        self.assertIn("repaired", report)
        self.assertIn("unrecoverable", report)
        self.assertIn("Pickup required", msg)
        issues[0]["checked_output_sha256"] = "different"
        save(problem, issues)
        with self.assertRaisesRegex(ValueError, "active rendered checksum"):
            self.run_tool("handoff", "--issues", str(problem))

    def test_detects_silent_native_footage(self):
        import subprocess

        silent = self.src / "A" / "silent.mov"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=s=160x90:r=24",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=24000:cl=mono",
                "-t",
                "3",
                "-c:v",
                "mpeg4",
                "-c:a",
                "pcm_s16le",
                str(silent),
            ],
            check=True,
        )
        self.run_tool("ingest", f'A={self.src/"A"}')
        self.run_tool("prepare")
        result = self.run_tool("handoff")
        self.assertFalse(result["ready"])
        self.assertIn(
            "near-silence", (self.job / "Internal" / "repair-queue.json").read_text()
        )


if __name__ == "__main__":
    unittest.main()
