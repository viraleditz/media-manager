"""Create a synthetic two-camera shoot for a clean, private installation test."""

import argparse
import json
import subprocess
import wave
from pathlib import Path
import numpy as np


def make(root, take=0, seconds=14):
    rng = np.random.default_rng(1951 + take)
    sr = 24000
    pad = 0.35
    samples = int((seconds + pad) * sr)
    t = np.arange(samples) / sr
    # Nonperiodic syllable envelopes and harmonics make wrong-take and offset tests meaningful.
    voice = np.zeros(samples)
    pos = 0
    while pos < samples:
        n = min(samples - pos, int(rng.uniform(0.07, 0.38) * sr))
        u = np.arange(n) / sr
        f = rng.uniform(105, 390)
        v = (
            np.sin(2 * np.pi * (f * u + 45 * u * u))
            + 0.34 * np.sin(2 * np.pi * 2.1 * f * u)
        ) * 0.24
        voice[pos : pos + n] = v * np.hanning(n)
        pos += n + int(rng.uniform(0.025, 0.22) * sr)
    # Camera B begins 350 ms after A. The better recording switches halfway through.
    for label, offset in [("A", 0), ("B", int(pad * sr))]:
        folder = root / label
        folder.mkdir(parents=True, exist_ok=True)
        x = voice[offset : offset + int(seconds * sr)]
        noisy = (
            (np.arange(len(x)) < len(x) // 2)
            if label == "B"
            else (np.arange(len(x)) >= len(x) // 2)
        )
        sig = x + (0.001 + 0.042 * noisy) * rng.normal(size=len(x))
        with wave.open(str(folder / f"take{take}.tmp.wav"), "wb") as out:
            out.setparams((1, 2, sr, 0, "NONE", ""))
            out.writeframes(np.clip(sig * 32767, -32768, 32767).astype("<i2").tobytes())
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"color={'blue' if label=='A' else 'red'}:s=320x180:r=24",
                "-i",
                str(folder / f"take{take}.tmp.wav"),
                "-t",
                str(seconds),
                "-c:v",
                "mpeg4",
                "-q:v",
                "6",
                "-c:a",
                "pcm_s16le",
                str(folder / f"take{take}.mov"),
            ],
            check=True,
        )
        (folder / f"take{take}.tmp.wav").unlink()
    return {
        "rank": take + 1,
        "source": f"A/take{take}.mov",
        "start": 2.0,
        "end": 6.0,
        "title": "The changing microphone",
        "category": "Microphone test",
        "assembly": "Use either angle at the documented times.",
        "reason": "The synthetic speaker and the switch are easy to verify.",
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("directory", type=Path)
    p.add_argument("--takes", type=int, default=1)
    args = p.parse_args()
    if args.directory.exists() and any(args.directory.iterdir()):
        p.error("Choose an empty fixture folder.")
    rows = [make(args.directory, i) for i in range(args.takes)]
    (args.directory / "review.json").write_text(json.dumps(rows, indent=2))
    print(args.directory.resolve())
