# Private job formats

A source ID is a camera label and its unchanged relative filename, such as `A/interview.mov`. All times are seconds. The matching equation is **B time = A time × rate + offset**. The engine measures and preserves these values in each decision. Use start and end on angle A's timeline when making mic decisions.

## Editorial rows

The input for `handoff --review PATH` is a JSON array. An assembly involving three recordings gets one row for each proposed cut with precise accompanying filenames and times in the assembly field. Each row references the primary source and has a unique ranking.

```json
[{"rank":1,"source":"A/take0.mov","start":2.0,"end":6.0,"title":"Why the sound changes halfway through","category":"Demonstration","assembly":"Use B/take0.mov at 1.65–5.65 seconds as the reverse angle.","reason":"The A/B comparison makes the change audible."}]
```

Rows may include `owner` and `deadline` when an assignment exists. The short guide shows up to three eligible cuts. The CSV keeps all ranks. Supply a private JSON array to `handoff --exclusions FILE`, for example:

```json
[{"source":"A/take0.mov","start":0.5,"end":2.0,"note":"Skip the off-record introduction."}]
```

Use a neutral instruction suitable for editors. Map the restricted time to every affected source. Primary-source overlaps are marked excluded. When any exclusions exist, each remaining proposed cut needs `"exclusions_checked":true` after the reviewer checks all assembly sources. Exclusions persist across handoff retries. Supply an explicitly reviewed empty array to clear them. Restrict sharing of an entire source by keeping it outside the delivery job. The time range setting governs editorial use of media shared with authorized editors.

## Mic decisions

`match` writes a measured match and proposed ranges under `decisions/`. Retain that filename and its match record. Edit the proposed ranges. Rows with a null mic selection stay native. A render of a complete edition takes all its reviewed decision files together. A later render with a subset changes the active index to that subset. Existing editor copies are retained.

```json
{"start":2.0,"end":6.0,"use":"b","channel":0,"gain_db":1.5,"listening_note":"The presenter stays clear on B left while A picks up another conversation."}
```

The full decision contains all channel measurements and the unmodified match. Hand-edited offsets and overlaps between incompatible decisions fail validation. After measurement, only three or more independent waveform anchors with a bounded linear fit can verify a match. Source time outside reliable anchors stays native. For very short or noisy overlaps, the media manager verifies alignment manually before release.

Ranges default to `"content":"dialogue"`. Use `"content":"ambience"` for an intentionally quiet non-dialogue interval that you have heard. Split a range when the speaker or the preferred mic changes. Set `gain_db` after listening to both sources at comparable volume. Listen again after encoding, particularly at gain changes.

The runner remeasures archived channel proxies in intervals of up to two seconds. Its active-level proxy uses the 85th percentile of 50 ms RMS windows, in dBFS. A local level below −38 dBFS raises a review when the signal has speech-like modulation or when a much louder alternate exists. A comparatively quiet selection below −30 dBFS can also raise a review if a corroborated alternate is at least 16 dB louder. The comparison inspects clipping, active-to-floor contrast and waveform agreement. These defaults screen for problems, while an operator must identify the intended speaker by listening. The full-programme LUFS, true peak and decoded active-level checks are distinct measurements. The receipt stores these in `levels`, `audio_validation_windows` and the selection's `audibility` fields. Native-only low active levels enter the private repair queue for a listening decision.

Jobs prepared by an older release can reuse the archive, proxies, sync evidence and decision files. Re-run the reviewed decisions before handoff. The versioned editor receipts carry `audio_qc_policy`. Rebuild the guide and use a new delivery edition for already shared shoots so editors can locate the checked copies.

## Audio repair and editor decisions

Give `handoff --issues audio-review.json --folder-url URL` a JSON array. Each record has the original source, exact source-relative start/end seconds, `type`, `severity`, `status`, `attempted` and `remaining`. The media manager owns rows marked `review`, `unresolved` or `improved`. These block the ready receipt and upload. A candidate marked REVIEW or “attempt repair” enters the same private queue. Edition upgrades reuse the archive and the existing review format. Existing editor troubleshooting strings stay private. Rerender prior copies for the new capture-metadata gate.

For a successful repair, set `status:"repaired"` and supply `checked_output_sha256` from the editor copy checked by ear. The times must be covered by rendered decisions. To classify intentional silence, B-roll or room tone, set `status:"intentional"`, explain the listening result and attach the SHA-256 of the active editor copy or native original. To resolve a prior flag, submit the same source/type/start/end identity. Resolve `editorial audio flag` and update the candidate's assembly/status before release.

```json
[{"source":"A/take0.mov","start":2,"end":5,"type":"competing dialogue","severity":"critical","status":"review","attempted":"Compared the two original mics.","remaining":"An alternate take is being checked."}]
```

The runner also flags sustained near-silence, a missing audio stream, sustained high peaks and hot rendered true peaks. Check intentional silent B-roll and record it as intentional if appropriate. The report describes the selected audio, including its native fallback sections. Automated measurements do not reliably detect every competing speaker, fan, motor or music bed. Listen to representative sections from every recording and every reported problem.

For any video delivered entirely in its native form, add a full-range record with `type:"native audio check"`, `status:"checked"`, start zero, end equal to the picture duration, actual archive `checked_output_sha256`, severity, listening notes in `attempted`, and `remaining`. A clean signal meter cannot establish listening coverage. Log defects as separate issues. A native check never cancels an open issue.

Only confirmed missing words become an editor-facing `unrecoverable` hold. Fill in `unavailable_dialogue`, a `source_checks` object keyed by each original checked, and the affected file's `checked_output_sha256`. Include all waveform-verified angles that overlap the line. Attach one prepared `fallback`:

- `{"kind":"alternate","source":"B/take1.mov","start":3.2,"end":5.7,"checked_output_sha256":"…"}` specifies the alternate take and exact edit. Use its actual active file hash.
- `{"kind":"clean_cut","source":"A/take0.mov","start":5.2,"end":8.1,"checked_output_sha256":"…"}` specifies the checked usable range. The substitute cannot cross an open issue or another hold.
- `{"kind":"pickup","line":"Please record the final sentence again.","why_no_clean_edit":"Both mics are masked and no take preserves the sentence."}` provides the exact words or a precise recording prompt after the alternatives have been exhausted.

`Internal/repair-queue.json` and `Internal/repair-evidence.json` stay on the runner. The editor guide and local `team-message.txt` contain the prepared decisions and first clear cuts. The operator reviews the team message and sends it through the authorized channel. The runner never sends it automatically.

For stationary noise, the native FFmpeg renderer accepts `denoise_db` (zero is off) and `noise_floor_db` in dBFS on the mic decision. Measure a representative quiet portion before setting the floor. Reopen the encoded angle and compare the treated speech at equal listening volume. Use `solo-plan SOURCE` for an unpaired recording. The generated decision uses `"use":"a"` for its native source. Include that decision alongside the rest of the edition in `render`. Keep a solo decision's ranges clear of any paired decisions targeting the same picture.

## Existing local transcripts

Each prepared video has an analysis folder named for its content hash under the job's `analysis/v2/`. To supply a transcript that an operator already verified, write `transcript.json` in that folder with an identifiable model or source and timestamped segments. Times should be relative to the video picture start. Keep verbatim speech separate from interpretive notes and avoid key names or credentials as model identifiers.

```json
{"model":"previously-reviewed-local-asr","segments":[{"start":0.2,"end":1.8,"text":"Listen to the second angle."}]}
```

The built-in local ASR uses whisper.cpp via the explicit model path, recording its SHA-256. Verify an imported transcript independently before team delivery.
