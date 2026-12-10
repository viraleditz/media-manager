import tempfile
import unittest
from pathlib import Path

from examples.dialogue_levels import make
from media import main, parser
from vemedia.audibility import POLICY
from vemedia.render import output_qc
from vemedia.store import command, read, save


class DialogueLevels(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.job = self.root / "job"
        self.a, self.b = "A/speech.mov", "B/speech.mov"

    def cli(self, *args):
        return main(parser().parse_args(["--job", str(self.job), *args]))

    def fixture(self, alternate="clean", quiet_after=0, loss_db=35):
        src = self.root / "src"
        make(src, alternate, quiet_after=quiet_after, loss_db=loss_db)
        self.cli("start", f'A={src/"A"}', f'B={src/"B"}')
        result = self.cli(
            "match", self.a, self.b, "--offset-hint", "0", "--range-seconds", "15"
        )
        self.assertTrue(result["verified"])
        self.path = Path(result["decision"])
        self.data = read(self.path)
        for row in self.data["ranges"]:
            row.update(
                use="a",
                channel=0,
                listening_note="Synthetic source A selected for comparison.",
            )
        save(self.path, self.data)

    def render(self):
        save(self.path, self.data)
        return self.cli("render", str(self.path), "--jobs", "2")

    def test_prevents_quiet_selection_and_checks_both_rendered_angles(self):
        self.fixture()
        with self.assertRaisesRegex(ValueError, "Quiet dialogue.*usable alternate"):
            self.render()
        self.assertFalse((self.job / "active-edits.json").exists())
        for row in self.data["ranges"]:
            row["use"] = "b"
        self.assertEqual(self.render()["verified_editor_copies"], 2)
        receipts = read(self.job / "active-edits.json")
        for receipt in receipts.values():
            self.assertEqual(receipt["audio_qc_policy"], POLICY)
            self.assertGreater(float(receipt["levels"]["integrated_lufs"]), -30)
            self.assertTrue(
                any(
                    x["rendered_active_dbfs"] > -30
                    for x in receipt["audio_validation_windows"]
                )
            )
        receipt = receipts[self.a]
        bad = self.root / "quiet-encode.mov"
        command(
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            self.job / receipt["file"],
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-c:v",
            "copy",
            "-af",
            "volume=-30dB",
            "-c:a",
            "aac",
            bad,
        )
        with self.assertRaisesRegex(ValueError, "Encoded dialogue is too quiet"):
            output_qc(
                self.job,
                read(self.job / "inventory.json"),
                self.a,
                bad,
                receipt["segments"],
            )
        receipts[self.a].pop("audio_qc_policy")
        save(self.job / "active-edits.json", receipts)
        with self.assertRaisesRegex(ValueError, "Re-run render"):
            self.cli("handoff")

    def test_turn_change_requires_choosing_the_other_mic_mid_take(self):
        self.fixture(quiet_after=4, loss_db=23)
        with self.assertRaisesRegex(ValueError, "Quiet dialogue.*usable alternate"):
            self.render()
        first = self.data["ranges"][0]
        self.data["ranges"] = [dict(first, end=4), dict(first, start=4, use="b")]
        self.assertEqual(self.render()["verified_editor_copies"], 2)
        for receipt in read(self.job / "active-edits.json").values():
            self.assertEqual(
                [s["source"] for s in receipt["segments"] if "audibility" in s],
                [self.a, self.b],
            )

    def check_damaged_alternate(self, defect, message):
        self.fixture(defect)
        with self.assertRaisesRegex(ValueError, message):
            self.render()
        for row in self.data["ranges"]:
            row["use"] = "b"
        with self.assertRaisesRegex(ValueError, "Selected dialogue.*(clipped|noisy)"):
            self.render()
        self.assertFalse(self.cli("handoff")["ready"])
        self.assertIn(
            "low active level",
            (self.job / "Internal" / "repair-queue.json").read_text(),
        )
        for row in self.data["ranges"]:
            row["use"] = "a"
            row["gain_db"] = 28
        self.assertEqual(self.render()["verified_editor_copies"], 2)
        for receipt in read(self.job / "active-edits.json").values():
            self.assertGreater(float(receipt["levels"]["integrated_lufs"]), -30)

    def test_loud_but_clipped_alternate(self):
        self.check_damaged_alternate("clipped", "louder but clipped")

    def test_loud_but_noisy_alternate(self):
        self.check_damaged_alternate("noise", "louder but (noisy|different)")


if __name__ == "__main__":
    unittest.main()
