# Private job formats

A source ID is a camera label and its unchanged relative filename, such as `A/interview.mov`. All times are seconds. The matching equation is **B time = A time × rate + offset**. The engine measures and preserves these values in each decision. Use start and end on angle A's timeline when making mic decisions.

## Editorial rows

The input for `handoff --review PATH` is a JSON array. An assembly involving three recordings gets one row for each proposed cut with precise accompanying filenames and times in the assembly field. Each row references the primary source and has a unique ranking.

```json
[{"rank":1,"source":"A/take0.mov","start":2.0,"end":6.0,"title":"Why the sound changes halfway through","category":"Demonstration","assembly":"Use B/take0.mov at 1.65–5.65 seconds as the reverse angle.","reason":"The A/B comparison makes the change audible."}]
```

## Mic decisions

`match` writes a measured match and proposed ranges under `decisions/`. Retain that filename and its match record. Edit the proposed ranges. Rows with a null mic selection stay native. A render of a complete edition takes all its reviewed decision files together. A later render with a subset changes the active index to that subset. Existing editor copies are retained.

```json
{"start":2.0,"end":6.0,"use":"b","channel":0,"gain_db":1.5,"listening_note":"The presenter stays clear on B left while A picks up another conversation."}
```

The full decision contains all channel measurements and the unmodified match. Hand-edited offsets and overlaps between incompatible decisions fail validation. After measurement, only three or more independent waveform anchors with a bounded linear fit can verify a match. Source time outside reliable anchors stays native. Extremely short or noisy overlaps may require a manual editor.

## Audio problems and editor action

Give `handoff --issues audio-review.json --folder-url URL` a JSON array of listening findings. Use the original filename and exact source-relative seconds. Include `type`, `severity` (critical, high, medium, low), `status` (unresolved, improved, repaired, intentional), `attempted`, `remaining`, and `editor_action`. Add `hold: true` for unusable dialogue. To claim a repair, listen to the rendered file and attach its `checked_output_sha256` from the active edit receipt. The reported time range must be covered by the actual reviewed mic decisions. A noise estimate alone cannot identify whose voice is intelligible.

```json
[{"source":"A/take0.mov","start":2,"end":5,"type":"competing dialogue","severity":"critical","status":"unresolved","attempted":"Listened to both mic channels and checked the alternate.","remaining":"The background voice masks the answer.","editor_action":"Hold this line and request another take.","hold":true}]
```

The runner also flags sustained near-silence, a missing audio stream, sustained high peaks and hot rendered true peaks. Check intentional silent B-roll and record it as intentional if appropriate. The report describes the selected audio, including its native fallback sections. Automated measurements do not reliably detect every competing speaker, fan, motor or music bed. Listen to representative sections from every recording and every reported problem.

`audio-issues.csv` contains the repair attempts and remaining actions. `team-message.txt` is a local draft with critical unresolved items first, followed by the first available cuts. Overlapping holds are marked in the ranked CSV and excluded from the first-cut list. The runner never sends this draft.

## Existing local transcripts

Each prepared video has an analysis folder named for its content hash under the job's `analysis/v2/`. To supply a transcript that an operator already verified, write `transcript.json` in that folder with an identifiable model or source and timestamped segments. Times should be relative to the video picture start. Keep verbatim speech separate from interpretive notes and avoid key names or credentials as model identifiers.

```json
{"model":"previously-reviewed-local-asr","segments":[{"start":0.2,"end":1.8,"text":"Listen to the second angle."}]}
```

The built-in local ASR uses whisper.cpp via the explicit model path, recording its SHA-256. Verify an imported transcript independently before team delivery.
