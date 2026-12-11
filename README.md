# Viral Editz Media Manager

Give editors either full-length camera angle with the clearest available dialogue. The runner archives the originals, matches simultaneous recordings, measures each mic, makes full-duration editor copies and verifies the rendered sound against the chosen recording. It also builds a ranked cut list, suggested on-screen titles, source-relative timecodes, assembly notes, transcripts and a folder guide.

**Start here:** Download a [release](https://github.com/viraleditz/media-manager/releases) or clone the repository. Give [SKILL.md](SKILL.md) to your assistant. For a phone-only chat, follow the [iPhone instructions](docs/iphone.md). All heavy processing runs on your workstation or a runner that can read your footage. No AI service, account or model key is required for local processing.

## Repeat a shoot faster

A new shoot uses the same intake, audio checks and editor handoff. A rerun checks the destination and sends missing files. For a corrected edition, identify the earlier approved Drive folder to reuse unchanged media. Each edition gets its own checked files and guide links.

```sh
.venv/bin/python media.py --job JOB deliver --remote team:Shoot/Edition-2 --team-email editors@example.org --reuse-from team:Shoot/Edition-1
.venv/bin/python examples/time_budget.py --baseline-hours 12 --pending-gb 120 --upload-mbps 100 --reserve-minutes 30
```

Replace the example paths, account and measurements with the current shoot's details. The editor opens one page with client exclusions and up to three suggested cuts. The full ranked sheet retains original filenames and exact timecodes. [Measured performance and reproduction](docs/verification.md)

## Install once

For an assistant with a skills directory, unpack the release ZIP there and enable the `viral-editz-media-manager` skill. Others can read the same SKILL.md from any checkout. Install the runner dependencies on the computer doing the processing.

Use Python 3.11–3.14, FFmpeg/ffprobe 8 or newer, and a drive with room for the shoot and editor copies. The tested versions are in [verification](docs/verification.md). On Windows use `.venv\Scripts\python.exe` in place of `.venv/bin/python`.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python media.py --help
```

## Try a two-angle shoot

Create the demo in an empty temporary directory. It contains generated tones shaped like dialogue, a known clock offset and a mic-quality change. You can listen to both angles, compare the numbers and render a pair safely.

```sh
.venv/bin/python examples/demo.py /tmp/ve-demo
.venv/bin/python media.py --job /tmp/ve-job start --jobs 2 A=/tmp/ve-demo/A B=/tmp/ve-demo/B
.venv/bin/python media.py --job /tmp/ve-job match A/take0.mov B/take0.mov --range-seconds 6
```

Use the printed decision filepath with `audition` and `render`. Inside each reviewed range, choose `a` or `b` in `use`, optionally select a zero-based microphone channel and enter a brief listening note. Split ranges when the mic changes. Timing uses angle A; the file gives the offset and drift for B. For this demo, listen to A before 7 seconds on A's timeline and B afterward. The runner checks the saved waveform evidence before rendering.

```sh
# Replace DECISION with the filepath printed by match.
.venv/bin/python media.py --job /tmp/ve-job audition DECISION --start 2 --seconds 4
.venv/bin/python media.py --job /tmp/ve-job render DECISION --jobs 2
.venv/bin/python media.py --job /tmp/ve-job handoff --review /tmp/ve-demo/review.json
```

Open `job/guide/START HERE.md`, `ranked-cuts.csv`, `originals.csv` and `audio-map.csv`. The local delivery tree stores originals under `Originals/` and versioned edits under `Editor copies/`. The Drive publisher resolves the editor guide links to the verified remote file IDs. [Complete operator workflow](SKILL.md)

If one person sounds distant, listen to that person's line on both recordings. The runner checks short dialogue windows for level loss, clipping and a louder noise floor. It checks the decoded editor copy again. A quiet interviewer can need a different mic from the presenter in the same take. Upgrading an existing job? Run `render` again with its reviewed decisions, then publish a new verified edition. [Audio decisions and holds](docs/formats.md)

## Use your own assistant

The media manager compares the recordings, aligns the clearest mic, adjusts gain, removes noise where possible and checks the finished files. Feed the listening findings to `handoff --issues audio-review.json`. Open repairs stay in `Internal/repair-queue.json` and block delivery. The released guide contains precise edit decisions. For unrecoverable words, the manager provides a checked alternate, an exact clean cut or a pickup line. [Repair and hold format](docs/formats.md)

| Where you work | How to use it |
| --- | --- |
| Claude Code, Codex CLI or Gemini CLI | Open the checkout, ask the assistant to read SKILL.md and give it the source folders and job folder. Let it run the documented CLI using its shell permission. |
| Claude, ChatGPT, Gemini, Grok or another chat | Attach or paste SKILL.md. Run the generated commands on a workstation or give the chat a trusted shell integration you already use. Return the JSON receipts or low-resolution review materials. |
| iPhone | Import unmodified originals to the runner. Use Shortcuts over SSH to start preparation and read progress. Your mobile chat can review the guide and returned results. |
| A workstation without an AI assistant | Run the CLI, listen to the A/B WAVs and fill the decision files yourself. |

Model-neutral instructions and JSON are the integration surface. Tool access and iPhone file permissions depend on the host app. This release includes no always-on server or cloud-processing account.

## Speed

With the 1.0.3 release gate, six synthetic two-angle takes took a median **10.99 seconds with one worker and 4.71 seconds with four (2.33×)**. Both settings produced 12 byte-identical editor copies, checked 208 audible windows and passed the handoff gate. The local benchmark excludes USB import, transcription inference, human listening and upload. Adjust `--jobs` for the runner's memory and bandwidth. Resuming reuses verified originals, audio caches and versioned receipts. [Timings](docs/benchmark-v1.0.3.json) · [Method and exclusions](docs/verification.md)

## Workflow

![Footage workflow](docs/diagrams/workflow.svg)

[Editable diagram](docs/diagrams/workflow.dot) · [iPhone capture and control](docs/iphone.md) · [Command reference and publication boundaries](SKILL.md) · [License](LICENSE)
