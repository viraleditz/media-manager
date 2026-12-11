# Verification and performance

The synthetic workflow tests cover two recordings with a 350 ms offset, an in-take mic change, independent archive checksums, a repeated-run cache hit, unrelated takes, a modified source, a corrupt archive, silent native audio, a repaired issue tied to a rendered checksum, an unresolved overlap held from the cut list, and an attempted edit of measured alignment. The runner reopens both editor copies and checks waveform alignment, video packet checksum, running time, orientation, color metadata, programme loudness and true peak.

## Reproduce

```sh
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python examples/benchmark.py --takes 6 --workers 4 --rounds 3
```

The measured local benchmark produced **12 byte-identical editor copies** at both worker settings. A fresh job directory was created for each trial. Trials alternated their order and included ingest, SHA-256 archive readback, preparation, waveform matching, synthetic mic decisions, both-angle rendering, output checks, issue measurement and the editor guide. Fixture generation was outside the clock. Exact per-run timings and medians are in [benchmark.json](benchmark.json). OS file caches were available to both settings. The benchmark does not measure real human listening, USB transfer, model inference, remote API throttling, upload bandwidth or remote message delivery. Time those stages separately on the next production shoot before quoting a whole-job improvement.

| Release | Median, one worker | Median, four workers | Speedup | Decoded audio windows |
| --- | ---: | ---: | ---: | ---: |
| [1.0.0](benchmark.json) | 9.48 s | 3.51 s | 2.70× | 192 |
| [1.0.1](benchmark-v1.0.1.json) | 14.46 s | 5.12 s | 2.82× | 208 |
| [1.0.3](benchmark-v1.0.3.json) | 10.99 s | 4.71 s | 2.33× | 208 |

Each comparison uses the same version at both worker settings. Local machine load differed between releases. Use the command above on the intended runner to choose its worker count.

## Verified transfers in 1.1.0

The transfer benchmark compares this publisher with the actual 1.0.3 publisher using generated media, real rclone and separate empty destinations. The runner-to-storage path is capped at 6 MiB/s. Remote-to-remote copies use the same local backend. Google authentication and Drive object IDs are simulated. Each edition's final file paths and SHA-256 digests must match between implementations. Fixture generation, operator review and media processing are outside the timer.

| 313-file fixture, three alternating rounds | 1.0.3 median | 1.1.0 median |
| --- | ---: | ---: |
| First delivery | 7.00 s | 7.00 s |
| Recheck the completed edition | Immutable guide timestamp error | 0.225 s |
| New edition reusing all 313 media files | 7.02 s | 0.573 s |

Reissuing unchanged footage was 12.26× faster. The initial upload remained bandwidth-bound. Across the two editions 630 files matched byte for byte, including link-rewritten guides. [Raw timings](benchmark-delivery-v1.1.0.json)

In a second run, the initial edition contained 235 files and another 78 arrived for the revision. Publishing the full 313-file edition took **2.17 s**, down from **6.92 s** (3.19×; 31.4% of the previous time). All 552 output files across the two editions matched the baseline, including the guides. The initial 235-file upload took 5.24 s versus 5.27 s. These numbers apply to the delivery stage under the test conditions. [Late-media timings](benchmark-late-media-v1.1.0.json)

```sh
git clone --branch v1.0.3 --depth 1 https://github.com/viraleditz/media-manager.git /tmp/media-manager-baseline
.venv/bin/python examples/benchmark_delivery.py --baseline /tmp/media-manager-baseline
.venv/bin/python examples/benchmark_delivery.py --baseline /tmp/media-manager-baseline --late-files 78
```

Intake, render and handoff write stage times to the private job. Use `examples/time_budget.py --help` to compare the next real job against a matching baseline from first intake to verified Drive delivery. Record the team notification separately. Tests cover partial resume, corrupt objects, duplicate paths, missing provider hashes, account mismatch, prior-edition matching, changed files, editorial exclusions and readback of previously archived files.

## Quiet dialogue regression

The [simultaneous-source fixture](../examples/dialogue_levels.py) generates modulated tones and room noise. At default settings, angle A records the same event 35 dB below B. With A selected, 1.0.0 accepted the A editor copy at −47.1 LUFS, including its waveform check. In 1.0.1 the render refuses this selection. B produces −12.0 LUFS on both angles, with 20 checked waveform/level windows. Those are measured fixture results, not dialogue delivery targets.

The [executable regressions](../tests/test_audibility.py) also exercise a 23 dB drop partway through one take, loud clipped or noisy alternatives, a quiet clean recording raised by 28 dB, an independently attenuated encode, and an old receipt presented for handoff. With the quiet clean mic raised, all four angle/defect combinations measured between −19.1 and −18.9 LUFS. A 30 dB level reduction applied after encoding failed the independent output check even though the timing still matched.

```sh
.venv/bin/python -m unittest discover -s tests -p test_audibility.py -v
.venv/bin/python examples/dialogue_levels.py /tmp/ve-dialogue --quiet-after 4 --loss-db 23
```

## Tested paths

The [repair-gate tests](../tests/test_repair_gate.py) cover a previously ready job revoked by an open issue, an unfinished repair staying private on retries, an unreviewed native original, an editorial row marked REVIEW or “attempt repair”, the exact replacement interval and checksum, and the pickup fallback. A native-timebase FFmpeg denoise on generated modulated audio reduced its measured background floor by over 3 dB, retained active level within 8 dB and matched waveform timing within 10 ms. A synthetic MOV fixture with captured time and a native timecode track was deliberately stripped and rejected. The metadata check compares timecode, captured timestamps, video side-data and auxiliary track signatures exposed by FFprobe. Proprietary track payloads still require format-specific verification.

- macOS arm64, Python 3.14.7, NumPy 2.3.5, SciPy 1.17.0 and FFmpeg 9.0.1.
- For 1.0.0, a separate clean checkout and new virtual environment installed the pinned dependencies, passed all seven original regression tests, generated a timestamped still, and rediscovered the known two-angle match through the documented CLI. The 1.0.1 suite adds four dialogue audibility regressions.
- A generated spoken sentence was transcribed using the installed whisper.cpp CLI and a local large-v3-turbo model. The exported transcript contained both expected lines with timestamps.
- The macOS USB adapter compiled and listed available capture devices. A fresh physical iPhone import with the release binary and a tap-through of the iOS Shortcuts interface were not exercised in this test. The host-side Shortcuts command returned the real local job count.
- The Google Drive publisher verifies the authenticated Drive identity, original hashes, decision-specific rendered hashes, remote hashes and IDs. Tests use a simulated remote for reproducibility. Use the receipt from the particular team's authorized live delivery to establish cloud completion.
- The [optional GitHub Actions workflow](../examples/github-actions.yml) runs the synthetic pipeline on Linux and compiles the USB adapter on macOS when installed under `.github/workflows/` by a repository operator with workflow permission. The release account can publish repository content but cannot install Actions workflows; this release's integration checks ran locally on macOS. Native Windows and individual mobile chat clients have not been certified end to end.

No client recordings, transcript extracts, footage links, recipients, identifiers or accounts are included in these examples.

## Release security checks

On December 10, 2026, Bandit reported zero medium or high findings for the 1.1.0 runner and modules. A dependency audit found no known advisories for the two pinned packages. The separate Codex Security scan scoped to the transfer module stopped at its cost ceiling during preflight. Its vulnerability review is incomplete.

For 1.0.3 on December 10, 2026, Bandit reported zero medium or high findings and the pinned dependency audit reported no known advisories. The separate scoped Codex Security review of the repair gate stopped at its cost ceiling while reviewing files. Its final report retained zero findings and marked the scan incomplete.

For 1.0.1 on December 10, 2026, the scoped Codex Security review of the new audibility module reached report writing and stopped at its configured cost ceiling. The final report retained zero findings and marked the scan incomplete. Bandit reported zero medium or high findings across the Python runner and adapters. The audit of the two pinned Python dependencies reported no known advisories. Version 1.0.2 corrects the scan status in these notes and contains the same runner as 1.0.1.

For 1.0.0, the pinned Python dependency audit reported no known advisories on December 10, 2026. Bandit checked the runner and phone adapter and reported zero medium or high findings after the Drive identity request was restricted to a fixed HTTPS host without redirects. The scoped Codex Security scan of the archive/Drive boundary and phone runner stopped at its configured cost ceiling during threat modeling. It did not complete a vulnerability review. The tests independently exercise account mismatch, remote checksum mismatch and source tampering. Reassess the release for each deployment environment.
