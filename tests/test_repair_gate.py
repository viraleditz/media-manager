from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from examples.dialogue_levels import make
from media import main, parser
from vemedia.audibility import stats
from vemedia.handoff import deliver
from vemedia.metadata import probe, verify_shot
from vemedia.store import command, read, save


class RepairGate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src = self.root / "src"
        self.job = self.root / "job"
        self.source = "B/speech.mov"
        self.findings = self.root / "reviewed-audio.json"
        make(self.src, "noise")
        self.cli("start", f"B={self.src/'B'}")
        self.sha = read(self.job / "inventory.json")[self.source]["sha256"]
        self.assertFalse(self.cli("handoff")["ready"])
        save(
            self.findings,
            [
                {
                    "source": self.source,
                    "type": "native audio check",
                    "severity": "low",
                    "status": "checked",
                    "start": 0,
                    "end": 9,
                    "attempted": "Checked the native recording through every speaker turn.",
                    "remaining": "Recorded separately when further work is needed.",
                    "checked_output_sha256": self.sha,
                }
            ],
        )
        self.assertTrue(self.cli("handoff", "--issues", str(self.findings))["ready"])
        self.issue = {
            "source": self.source,
            "start": 2,
            "end": 4,
            "type": "background noise",
            "severity": "high",
            "status": "review",
            "attempted": "Located the recorded words.",
            "remaining": "Steady noise underneath the line.",
            "editor_action": "Choose a microphone and run noise reduction.",
        }

    def cli(self, *args):
        return main(parser().parse_args(["--job", str(self.job), *args]))

    def handoff(self, **fields):
        save(self.findings, [{**self.issue, **fields}])
        return self.cli("handoff", "--issues", str(self.findings))

    def test_operator_exclusions_and_short_editor_guide(self):
        review = self.root / "ranks.json"
        exclude = self.root / "exclusions.json"
        save(
            exclude,
            [
                {
                    "source": self.source,
                    "start": 0,
                    "end": 1,
                    "note": "Skip the opening.",
                }
            ],
        )
        rows = [
            {
                "source": self.source,
                "rank": n + 1,
                "start": n,
                "end": n + 1,
                "title": f"Candidate {n+1}",
                "category": "Demo",
                "assembly": "One angle",
                "reason": "Clear answer",
                "owner": "Lead clipper",
                "deadline": "Friday",
                "exclusions_checked": n != 1,
            }
            for n in range(6)
        ]
        save(review, rows)
        result = self.cli(
            "handoff", "--review", str(review), "--exclusions", str(exclude)
        )
        self.assertEqual(result["held_cuts"], 2)
        self.assertEqual(self.cli("handoff", "--review", str(review))["held_cuts"], 2)
        guide = (self.job / "guide/START HERE.md").read_text()
        self.assertIn("Skip the opening", guide)
        self.assertIn("Lead clipper", guide)
        self.assertIn("Friday", guide)
        self.assertIn("Candidate 3", guide)
        self.assertNotIn("Candidate 1", guide)
        self.assertNotIn("Candidate 6", guide)
        self.assertIn("Candidate 6", (self.job / "guide/ranked-cuts.csv").read_text())

    def test_open_repair_blocks_old_delivery_and_survives_omission(self):
        self.assertTrue(self.cli("handoff")["ready"])
        self.assertFalse(self.handoff()["ready"])
        self.assertFalse(self.cli("handoff")["ready"])
        save(self.findings, [])
        self.assertFalse(self.cli("handoff", "--issues", str(self.findings))["ready"])
        with patch("vemedia.handoff.command") as network, self.assertRaisesRegex(
            ValueError, "Handoff blocked"
        ):
            deliver(self.job, "team:sample", "editors@example.org")
        network.assert_not_called()
        self.assertEqual(
            read(self.job / "Internal" / "repair-queue.json")[0]["owner"],
            "media manager",
        )
        self.assertNotIn(
            "noise reduction", (self.job / "guide" / "team-message.txt").read_text()
        )

        path = Path(self.cli("solo-plan", self.source)["decision"])
        dec = read(path)
        dec["ranges"][0].update(
            use="a",
            channel=0,
            denoise_db=18,
            noise_floor_db=-20,
            listening_note="Apply spectral noise reduction to the native microphone.",
        )
        save(path, dec)
        self.assertEqual(self.cli("render", str(path))["verified_editor_copies"], 1)
        receipt = read(self.job / "active-edits.json")[self.source]

        def levels(file):
            pcm = command(
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-i",
                file,
                "-vn",
                "-ar",
                "8000",
                "-ac",
                "1",
                "-f",
                "s16le",
                "-",
            )
            active, contrast, _ = stats(np.frombuffer(pcm, dtype="<i2")[8000:-8000])
            return active, active - contrast

        active, native_floor = levels(self.src / self.source)
        rendered_active, rendered_floor = levels(self.job / receipt["file"])
        self.assertLess(rendered_floor, native_floor - 3)
        self.assertGreater(rendered_active, active - 8)
        self.assertLess(
            max(abs(x["offset_ms"]) for x in receipt["audio_validation_windows"]), 10
        )
        self.assertFalse(
            self.handoff(status="improved", checked_output_sha256=receipt["sha256"])[
                "ready"
            ]
        )
        result = self.handoff(
            status="repaired",
            checked_output_sha256=receipt["sha256"],
            attempted="Applied denoise and checked surrounding speech.",
            remaining="None.",
        )
        self.assertTrue(result["ready"])
        self.assertEqual(read(self.job / "Internal" / "repair-queue.json"), [])
        self.assertNotIn(
            "run noise reduction", (self.job / "guide" / "audio-issues.csv").read_text()
        )

    def test_ranked_candidate_with_review_or_attempt_repair_is_internal(self):
        path = self.root / "candidate.json"
        cut = {
            "rank": 1,
            "category": "Demonstration",
            "source": self.source,
            "start": 2,
            "end": 4,
            "title": "Answer",
            "reason": "Contains the full answer.",
            "assembly": "Use the listed view.",
            "status": "REVIEW",
        }
        save(path, [cut])
        self.assertFalse(self.cli("handoff", "--review", str(path))["ready"])
        cut.update(status="cut", assembly="Attempt repair before cutting.")
        save(path, [cut])
        self.assertFalse(self.cli("handoff", "--review", str(path))["ready"])
        self.assertEqual(
            read(self.job / "Internal" / "repair-queue.json")[0]["type"],
            "editorial audio flag",
        )
        cut.update(assembly="Use the clean range.")
        save(path, [cut])
        self.assertFalse(self.cli("handoff", "--review", str(path))["ready"])
        save(
            self.findings,
            [
                dict(
                    self.issue,
                    type="editorial audio flag",
                    status="intentional",
                    checked_output_sha256=self.sha,
                    attempted="Listened to the native take.",
                    remaining="Intentional background in this demonstration.",
                )
            ],
        )
        self.assertTrue(
            self.cli("handoff", "--review", str(path), "--issues", str(self.findings))[
                "ready"
            ]
        )
        self.assertIn("Answer", (self.job / "guide" / "team-message.txt").read_text())

    def test_unrecoverable_requires_a_checked_precise_fallback(self):
        hold = dict(
            status="unrecoverable",
            unavailable_dialogue="Last word of the question.",
            checked_output_sha256=self.sha,
            source_checks={
                self.source: "Listened to the native mic, attempted gain and noise reduction. The word stays masked."
            },
        )
        self.assertFalse(self.handoff(**hold)["ready"])
        same = {
            "kind": "clean_cut",
            "source": self.source,
            "start": 2,
            "end": 3,
            "checked_output_sha256": self.sha,
        }
        self.assertFalse(self.handoff(**hold, fallback=same)["ready"])
        same.update(start=6, end=8, checked_output_sha256="stale")
        self.assertFalse(self.handoff(**hold, fallback=same)["ready"])
        same["checked_output_sha256"] = self.sha
        self.assertTrue(self.handoff(**hold, fallback=same)["ready"])
        msg = (self.job / "guide" / "team-message.txt").read_text()
        self.assertIn("Use clean cut B/speech.mov from 6.000s to 8.000s.", msg)
        self.assertNotIn("noise reduction", msg)
        self.assertFalse(
            self.handoff(
                **hold, fallback={"kind": "pickup", "line": "What did you hear?"}
            )["ready"]
        )
        self.assertTrue(
            self.handoff(
                **hold,
                fallback={
                    "kind": "pickup",
                    "line": "What did you hear?",
                    "why_no_clean_edit": "No other recording contains this full question.",
                },
            )["ready"]
        )

    def test_alternate_requires_both_mics_and_a_checked_different_recording(self):
        other = self.root / "alt-source"
        make(other, "clean", quiet_after=9)
        self.cli("start", f"Alternate={other/'B'}")
        alt = "Alternate/speech.mov"
        sha = read(self.job / "inventory.json")[alt]["sha256"]
        save(
            self.findings,
            [
                dict(
                    self.issue,
                    source=alt,
                    start=0,
                    end=9,
                    type="native audio check",
                    status="checked",
                    checked_output_sha256=sha,
                )
            ],
        )
        self.assertTrue(self.cli("handoff", "--issues", str(self.findings))["ready"])
        self.assertTrue(
            self.cli("match", self.source, alt, "--offset-hint", "0")["verified"]
        )
        hold = dict(
            status="unrecoverable",
            unavailable_dialogue="First clause.",
            checked_output_sha256=self.sha,
            source_checks={self.source: "Required words masked."},
            fallback={
                "kind": "alternate",
                "source": alt,
                "start": 6,
                "end": 8,
                "checked_output_sha256": sha,
            },
        )
        self.assertFalse(self.handoff(**hold)["ready"])
        hold["source_checks"][
            alt
        ] = "Original line masked but the repeated line starting at 6s is usable."
        self.assertTrue(self.handoff(**hold)["ready"])
        self.assertIn(
            "Use alternate Alternate/speech.mov from 6.000s to 8.000s",
            (self.job / "guide" / "team-message.txt").read_text(),
        )

    def test_timecode_capture_metadata_holds_a_damaged_remux(self):
        tagged = self.root / "tagged.mov"
        stripped = self.root / "stripped.mov"
        command(
            "ffmpeg",
            "-v",
            "error",
            "-i",
            self.src / self.source,
            "-c",
            "copy",
            "-timecode",
            "01:02:03:00",
            "-metadata",
            "creation_time=2025-03-04T10:11:12Z",
            tagged,
        )
        command(
            "ffmpeg",
            "-v",
            "error",
            "-i",
            tagged,
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-c",
            "copy",
            "-map_metadata",
            "-1",
            "-write_tmcd",
            "0",
            stripped,
        )
        original = probe(tagged)
        self.assertTrue(verify_shot(original, original)["auxiliary_tracks"])
        with self.assertRaisesRegex(ValueError, "Capture metadata changed"):
            verify_shot(original, probe(stripped))
