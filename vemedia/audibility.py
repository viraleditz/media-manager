"""Conservative dialogue audibility checks. dBFS here is an RMS proxy, not LUFS."""

import numpy as np
from .store import RATE, audio_data
from .sync import ncc

POLICY = "dialogue-and-source-metadata-2"
QUIET_DBFS = -38.0
HEALTHY_DBFS = -34.0


def stats(pcm):
    """Local active/floor dBFS from 50 ms windows. Input is signed 16-bit PCM."""
    x = np.asarray(pcm, dtype=np.float64).reshape(-1) / 32768.0
    size = RATE // 20
    if len(x) < size:
        return None
    rms = 10 * np.log10(
        np.maximum(
            np.mean(x[: len(x) // size * size].reshape(-1, size) ** 2, axis=1), 1e-12
        )
    )
    floor, active = np.percentile(rms, [15, 85])
    return float(active), float(active - floor), float(np.mean(np.abs(x) > 0.98))


def similarity(left, right):
    # A loud extra voice or stationary noise cannot qualify simply for being loud.
    n = min(len(left), len(right))
    pad = int(0.045 * RATE)
    if n < 4 * pad:
        return 0.0
    y = np.asarray(left[pad : n - pad : 2], dtype=float)
    x = np.asarray(right[:n:2], dtype=float)
    if np.std(y) < 3 or np.std(x) < 3:
        return 0.0
    return float(np.max(abs(ncc(x, y))))


def read_range(pcm, info, start, end):
    a = max(0, round((start - info["audio_offset"]) * RATE))
    b = max(0, round((end - info["audio_offset"]) * RATE))
    return pcm[a:b]


def check_damaged_choice(signal, level, other, source, start, end):
    active, contrast, clipped = level
    high_floor = active - contrast > -32 and contrast < 18
    if clipped <= 0.003 and not high_floor:
        return
    for channel in range(other.shape[1]):
        alternate = other[:, channel]
        measured = stats(alternate)
        if measured is None:
            continue
        strength, dynamic, distortion = measured
        if strength < -56 or distortion > 0.001 or dynamic < 12:
            continue
        # The clearer alternate can be quiet enough to need a gain adjustment.
        if clipped <= 0.003 and dynamic - contrast < 12:
            continue
        if similarity(signal, alternate) < 0.52:
            continue
        issue = "clipped" if clipped > 0.003 else "noisy or poorly separated"
        raise ValueError(
            f"Selected dialogue in {source} at A {start:.2f}–{end:.2f}s is {issue}. "
            f"Audition alternate channel {channel} ({strength:.1f} active dBFS), "
            "apply measured clean gain if appropriate, or leave this section native and mark it HOLD."
        )


def screen_selection(job, entries, match, row):
    kind = row.get("content", "dialogue")
    if kind not in ("dialogue", "ambience"):
        raise ValueError("Use dialogue or ambience for the mic range content")
    if kind == "ambience":
        return {"content": "ambience", "screened_windows": 0}
    ainfo, apcm = audio_data(job, match["a"], entries)
    binfo, bpcm = audio_data(job, match["b"], entries)
    selected = row["use"]
    ch = row.get("channel")
    gain = row.get("gain_db", 0)
    # Keep checks local so long takes cannot hide one muted answer in their average.
    samples = []
    windows = 0
    for lo in np.arange(row["start"], row["end"], 2.0):
        hi = min(lo + 2.0, row["end"])
        r = match["rate"]
        o = match["offset"]
        aa = read_range(apcm, ainfo, lo, hi)
        bb = read_range(bpcm, binfo, lo * r + o, hi * r + o)
        chosen, other = (aa, bb) if selected == "a" else (bb, aa)
        signal = np.mean(chosen, axis=1) if ch is None else chosen[:, ch]
        level = stats(signal)
        if level is None or not len(other):
            continue
        active, contrast, _ = level
        adjusted = active + gain
        windows += 1
        samples.append(round(adjusted, 2))
        check_damaged_choice(signal, level, other, match[selected], lo, hi)
        if adjusted >= -30:
            continue
        alternatives = []
        for channel in range(other.shape[1]):
            alt = other[:, channel]
            aa_stats = stats(alt)
            if aa_stats is None:
                continue
            strength, dynamic, clipped = aa_stats
            gap_needed = 10 if adjusted < QUIET_DBFS else 16
            if strength < HEALTHY_DBFS or strength - adjusted < gap_needed:
                continue
            if clipped > 0.003:
                reason = "clipped"
            elif dynamic < 6 or (
                strength - dynamic > -32 and dynamic < 18 and contrast - dynamic >= 12
            ):
                reason = "noisy or poorly separated"
            elif similarity(signal, alt) < 0.32:
                reason = "different sound or masked speech"
            else:
                reason = "usable"
            alternatives.append((reason, strength, channel))
        if alternatives:
            usable = next(
                (
                    v
                    for v in sorted(alternatives, key=lambda x: -x[1])
                    if v[0] == "usable"
                ),
                None,
            )
            if usable:
                action = f"Listen to the usable alternate channel {usable[2]} ({usable[1]:.1f} dBFS), switch mics or add measured clean gain."
            else:
                if adjusted >= QUIET_DBFS:
                    continue
                action = f"Alternate is louder but {alternatives[0][0]}; audition channels, raise the clean mic if usable, or leave this range native and mark it HOLD."
            raise ValueError(
                f"Quiet dialogue in {match[selected]} at A {lo:.2f}–{hi:.2f}s ({adjusted:.1f} active dBFS). {action}"
            )
        if adjusted < QUIET_DBFS and contrast >= 7 and active > -63 and hi - lo >= 0.30:
            raise ValueError(
                f"Quiet dialogue in {match[selected]} at A {lo:.2f}–{hi:.2f}s ({adjusted:.1f} active dBFS). Apply measured gain, or hold unusable dialogue in the editor report."
            )
    return {
        "content": "dialogue",
        "screened_windows": windows,
        "lowest_active_dbfs": min(samples) if samples else None,
    }


def output_level(reference, rendered, gain, dialogue):
    want = stats(reference)
    got = stats(rendered)
    if not want or not got:
        return None
    expected = min(-6.0, want[0] + gain)
    actual = got[0]
    if (
        dialogue
        and expected >= QUIET_DBFS
        and (actual < expected - 8 or actual < -41.0)
    ):
        raise ValueError(
            f"Encoded dialogue is too quiet ({actual:.1f} active dBFS; expected {expected:.1f}). Hold this copy and check the selected channel, gain and mux."
        )
    return round(actual, 1)


def require_current(receipts):
    if any(r.get("audio_qc_policy") != POLICY for r in receipts.values()):
        raise ValueError(
            "Re-run render with the reviewed mic decisions to check dialogue audibility before handoff or delivery."
        )
