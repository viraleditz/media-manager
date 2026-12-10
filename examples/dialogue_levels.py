"""Generate simultaneous clean/quiet camera recordings; no speaker or client data."""

from pathlib import Path
import subprocess
import tempfile
import wave
import numpy as np


def make(root, alternate="clean", seconds=9, quiet_after=0, loss_db=35):
    """A drops by loss_db after quiet_after. B carries the same event."""
    rng = np.random.default_rng(947)
    sr = 24000
    length = seconds * sr
    voice = np.zeros(length)
    position = 0
    while position < length:
        size = min(length - position, int(rng.uniform(0.11, 0.34) * sr))
        t = np.arange(size) / sr
        freq = rng.uniform(160, 420)
        voice[position : position + size] = (
            0.51
            * np.hanning(size)
            * (np.sin(2 * np.pi * freq * t) + 0.21 * np.sin(2 * np.pi * 2.7 * freq * t))
        )
        position += size + int(rng.uniform(0.04, 0.13) * sr)
    healthy = voice + 0.0008 * rng.normal(size=length)
    other = healthy.copy()
    if alternate == "clipped":
        other = np.clip(voice * 10, -1, 1)
    if alternate == "noise":
        other += 0.13 * rng.normal(size=length)
    quiet = healthy.copy()
    quiet[round(quiet_after * sr) :] *= 10 ** (-loss_db / 20)
    for name, sig in [("A", quiet), ("B", other)]:
        folder = Path(root) / name
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as tmp:
            wavefile = Path(tmp) / "voice.wav"
            with wave.open(str(wavefile), "wb") as f:
                f.setparams((1, 2, sr, 0, "NONE", ""))
                f.writeframes(
                    np.clip(sig * 32767, -32768, 32767).astype("<i2").tobytes()
                )
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=s=160x90:r=24",
                    "-i",
                    str(wavefile),
                    "-t",
                    str(seconds),
                    "-c:v",
                    "mpeg4",
                    "-c:a",
                    "pcm_s16le",
                    str(folder / "speech.mov"),
                ],
                check=True,
            )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--quiet-after", type=float, default=0)
    parser.add_argument("--loss-db", type=float, default=35)
    parser.add_argument(
        "--alternate", choices=["clean", "clipped", "noise"], default="clean"
    )
    args = parser.parse_args()
    if args.folder.exists() and any(args.folder.iterdir()):
        parser.error("Choose an empty fixture directory")
    make(
        args.folder, args.alternate, quiet_after=args.quiet_after, loss_db=args.loss_db
    )
