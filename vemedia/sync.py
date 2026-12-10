"""Match simultaneous sounds in independent windows; collect mic comparison evidence."""

import math
from pathlib import Path
import numpy as np
from scipy.signal import correlate
from .store import RATE, audio_data, analysis_dir, read, save


def mix(window):
    # Select the liveliest channel for the sync proxy, including inverted stereo.
    w = np.asarray(window, dtype=np.float32) / 32768
    return w[:, int(np.argmax(np.mean(w * w, axis=0)))]


def feature_file(job, key, entries):
    cache = analysis_dir(job, entries[key]) / "envelope.npy"
    if cache.is_file():
        return np.load(cache, mmap_mode="r")
    info, pcm = audio_data(job, key, entries)
    frame = RATE // 50
    result = []
    for start in range(0, len(pcm), frame * 2048):
        w = mix(pcm[start : start + frame * 2048])
        n = len(w) // frame
        if not n:
            continue
        power = abs(
            np.fft.rfft(w[: n * frame].reshape(n, frame) * np.hanning(frame), axis=1)
        )
        result.append(
            np.stack(
                [
                    np.log1p(power[:, a:b].sum(1))
                    for a, b in [(2, 8), (8, 20), (20, 40), (40, 76)]
                ],
                axis=1,
            )
        )
    if not result:
        raise ValueError("Too short to match")
    features = np.concatenate(result).astype("float32")
    features = np.diff(features, axis=0, prepend=features[:1])
    tmp = cache.with_suffix(".tmp.npy")
    np.save(tmp, features)
    tmp.replace(cache)
    return features


def ncc(search, sample):
    """Locally normalized cross-correlation, safe across quiet regions."""
    x = np.asarray(search, dtype="float64")
    y = np.asarray(sample, dtype="float64")
    y = y - y.mean()
    total = np.cumsum(np.r_[0.0, x])
    energy = np.cumsum(np.r_[0.0, x * x])
    n = len(y)
    den = np.maximum(
        0, energy[n:] - energy[:-n] - (total[n:] - total[:-n]) ** 2 / n
    ) * np.dot(y, y)
    return correlate(x, y, mode="valid", method="fft") / np.sqrt(np.maximum(den, 1e-12))


def rough_offsets(left, right):
    width = min(300, len(left) // 3, len(right) // 3)
    if width < 40:
        return []
    votes = []
    for t in np.unique(
        np.linspace(
            0, len(left) - width, min(31, max(3, len(left) // width)), dtype=int
        )
    ):
        sample = left[t : t + width]
        if np.std(sample) < 0.005:
            continue
        values = np.mean(
            [ncc(right[:, c], sample[:, c]) for c in range(left.shape[1])], axis=0
        )
        k = int(np.argmax(values))
        score = float(values[k])
        if score < 0.19:
            continue
        outside = values.copy()
        outside[max(0, k - 10) : k + 11] = -1.0
        if score - float(outside.max()) < 0.025:
            continue
        votes.append(((k - t) / 50, score))
    return [
        p
        for p, _ in sorted(
            votes,
            key=lambda row: sum(s for d, s in votes if abs(d - row[0]) < 0.35),
            reverse=True,
        )[:3]
    ]


def waveform_at(left, right, t, hint, width):
    i = int(t * RATE)
    j = int((t + hint) * RATE)
    lo = max(0, j - int(0.38 * RATE))
    hi = min(len(right), j + int((width + 0.38) * RATE))
    sample = mix(left[i : i + int(width * RATE)])
    if len(sample) < RATE or hi - lo < len(sample):
        return None
    x = mix(right[lo:hi])
    x = np.diff(x)
    sample = np.diff(sample)
    if np.std(sample) < 0.00008:
        return None
    values = np.abs(ncc(x, sample))
    k = int(np.argmax(values))
    peak = float(values[k])
    outside = values.copy()
    outside[max(0, k - int(0.045 * RATE)) : k + int(0.045 * RATE) + 1] = 0
    if peak < 0.20 or peak - float(outside.max()) < 0.055:
        return None
    return [round(t, 5), round((lo + k - i) / RATE, 6), round(peak, 4)]


def align(job, a, b, hint=None):
    entries = read(job / "inventory.json")
    ma, la = audio_data(job, a, entries)
    mb, lb = audio_data(job, b, entries)
    if a == b or entries[a]["camera"] == entries[b]["camera"]:
        raise ValueError("Select two different camera angles")
    candidates = (
        [hint + ma["audio_offset"] - mb["audio_offset"]]
        if hint is not None
        else rough_offsets(feature_file(job, a, entries), feature_file(job, b, entries))
    )
    best = None
    for delta in candidates:
        lo = max(0, -delta) + 0.03
        hi = min(len(la) / RATE, len(lb) / RATE - delta) - 0.03
        if hi - lo < 3:
            continue
        width = min(3.0, (hi - lo) / 4)
        points = np.linspace(lo, hi - width, min(25, max(4, math.ceil((hi - lo) / 16))))
        anchors = [v for t in points if (v := waveform_at(la, lb, t, delta, width))]
        if len(anchors) < 3:
            continue
        med = np.median([v[1] for v in anchors])
        anchors = [v for v in anchors if abs(v[1] - med) < 0.25]
        if len(anchors) < 3 or anchors[-1][0] - anchors[0][0] < min(
            12, 0.52 * (hi - lo)
        ):
            continue
        times = np.array([v[0] for v in anchors])
        d = np.array([v[1] for v in anchors])
        slope, intercept = np.polyfit(times, d, 1)
        residuals = abs(d - (slope * times + intercept))
        if abs(slope) > 0.0015 or max(residuals) > 0.025:
            continue
        scale = 1 + float(slope)
        shift = float(intercept) + mb["audio_offset"] - ma["audio_offset"] * scale
        # Confirm only the interval spanned by local matches (plus anchor duration).
        start = max(0, anchors[0][0] + ma["audio_offset"], -shift / scale)
        end = min(
            ma["duration"],
            anchors[-1][0] + width + ma["audio_offset"],
            (mb["duration"] - shift) / scale,
        )
        if end <= start:
            continue
        found = {
            "a": a,
            "b": b,
            "a_sha256": entries[a]["sha256"],
            "b_sha256": entries[b]["sha256"],
            "offset": round(shift, 7),
            "rate": round(scale, 9),
            "start": round(start, 5),
            "end": round(end, 5),
            "anchors": anchors,
            "max_residual_ms": round(float(max(residuals)) * 1000, 2),
            "verified": True,
        }
        if not best or len(anchors) > len(best["anchors"]):
            best = found
    return best or {
        "a": a,
        "b": b,
        "verified": False,
        "reason": "No unique multi-window waveform match. Keep original audio.",
    }


def levels(pcm, start, end):
    chunk = pcm[max(0, round(start * RATE)) : max(0, round(end * RATE))]
    frame = RATE // 20
    n = len(chunk) // frame
    if n < 2:
        return []
    # Levels per channel in a bounded interval; target-speaker identity needs listening.
    x = np.asarray(chunk[: n * frame], dtype=np.float32).reshape(n, frame, -1) / 32768
    rms = 10 * np.log10(np.maximum(np.mean(x * x, axis=1), 1e-10))
    rows = []
    for c in range(x.shape[2]):
        floor, active = np.percentile(rms[:, c], [15, 85])
        clip = float(np.mean(abs(x[:, :, c]) > 0.987))
        rows.append(
            {
                "channel": c,
                "active_dbfs": round(float(active), 1),
                "floor_dbfs": round(float(floor), 1),
                "contrast_db": round(float(active - floor), 1),
                "clipped_fraction": round(clip, 6),
            }
        )
    return rows


def compare(job, match, step):
    if not match.get("verified"):
        return []
    if not math.isfinite(step) or step <= 0:
        raise ValueError("Range length must be positive")
    entries = read(job / "inventory.json")
    ma, la = audio_data(job, match["a"], entries)
    mb, lb = audio_data(job, match["b"], entries)
    out = []
    t = match["start"]
    rate = match["rate"]
    offset = match["offset"]
    while t < match["end"] - 0.001:
        end = min(t + step, match["end"])
        a = levels(la, t - ma["audio_offset"], end - ma["audio_offset"])
        b = levels(
            lb,
            t * rate + offset - mb["audio_offset"],
            end * rate + offset - mb["audio_offset"],
        )
        out.append(
            {
                "start": round(t, 5),
                "end": round(end, 5),
                "a_channels": a,
                "b_channels": b,
                "use": None,
                "channel": None,
                "listening_note": "",
            }
        )
        t = end
    return out
