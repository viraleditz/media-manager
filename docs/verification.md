# Verification and performance

The synthetic workflow tests cover two recordings with a 350 ms offset, an in-take mic change, independent archive checksums, a repeated-run cache hit, unrelated takes, a modified source, a corrupt archive, silent native audio, a repaired issue tied to a rendered checksum, an unresolved overlap held from the cut list, and an attempted edit of measured alignment. The runner reopens both editor copies and checks waveform alignment, video packet checksum, running time, orientation, color metadata, programme loudness and true peak.

## Reproduce

```sh
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python examples/benchmark.py --takes 6 --workers 4 --rounds 3
```

The measured local benchmark produced **12 byte-identical editor copies** at both worker settings. A fresh job directory was created for each trial. Trials alternated their order and included ingest, SHA-256 archive readback, preparation, waveform matching, synthetic mic decisions, both-angle rendering, output checks, issue measurement and the editor guide. Fixture generation was outside the clock. Exact per-run timings and medians are in [benchmark.json](benchmark.json). OS file caches were available to both settings. The benchmark does not measure real human listening, USB transfer, model inference, remote API throttling, upload bandwidth or remote message delivery. Time those stages separately on the next production shoot before quoting a whole-job improvement.

The published benchmark checked **192 audible windows** and took a median **9.48 seconds sequentially** and **3.51 seconds with four workers** (2.70×). The jobs contained six synthetic two-angle takes. Use the benchmark command on the intended runner to select its worker count.

## Tested paths

- macOS arm64, Python 3.14.7, NumPy 2.3.5, SciPy 1.17.0 and FFmpeg 9.0.1.
- A separate clean checkout and new virtual environment installed the pinned dependencies, passed all seven regression tests, generated a timestamped still, and rediscovered the known two-angle match through the documented CLI.
- A generated spoken sentence was transcribed using the installed whisper.cpp CLI and a local large-v3-turbo model. The exported transcript contained both expected lines with timestamps.
- The macOS USB adapter compiled and listed available capture devices. A fresh physical iPhone import with the release binary and a tap-through of the iOS Shortcuts interface were not exercised in this test. The host-side Shortcuts command returned the real local job count.
- The Google Drive publisher verifies the authenticated Drive identity, original hashes, decision-specific rendered hashes, remote hashes and IDs. Tests use a simulated remote for reproducibility. Use the receipt from the particular team's authorized live delivery to establish cloud completion.
- The [optional GitHub Actions workflow](../examples/github-actions.yml) runs the synthetic pipeline on Linux and compiles the USB adapter on macOS when installed under `.github/workflows/` by a repository operator with workflow permission. The release account can publish repository content but cannot install Actions workflows; this release's integration checks ran locally on macOS. Native Windows and individual mobile chat clients have not been certified end to end.

No client recordings, transcript extracts, footage links, recipients, identifiers or accounts are included in these examples.

## Release security checks

The pinned Python dependency audit reported no known advisories on December 10, 2026. Bandit checked the runner and phone adapter and reported zero medium or high findings after the Drive identity request was restricted to a fixed HTTPS host without redirects. The scoped Codex Security scan of the archive/Drive boundary and phone runner stopped at its configured cost ceiling during threat modeling. It did not complete a vulnerability review. The tests independently exercise account mismatch, remote checksum mismatch and source tampering. Reassess the release for each deployment environment.
