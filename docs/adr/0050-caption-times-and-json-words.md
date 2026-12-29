# 0050 - Caption times from the words, and words in JSON

- Status: Accepted
- Date: 2026-12-03

## Context

- **How captions are timed today:** SRT and VTT wrap each segment's text at 42
  characters, two lines to a caption, and spread the segment's time over its captions
  by letter count (`_segment_cues`). The engine gives each of its words a start and an
  end, but captions never used them.
- **The claim to test:** that the words' own times would put captions nearer the speech.
  Whisper's token times are known to be weak, so this was measured before any change.
- **JSON has no words.** Schema 1 holds each segment's index, start, end and text.
  Extensions already add fields of their own to schema 1 files without a new number.

## The measurement (English only)

- **Rule fixed first** (3 December 2026, before any result): the figure is the mean
  absolute error in seconds of caption starts and ends against reference times, pooled
  over all measured boundaries. The gain is today's figure minus the figure with the
  words' times. The words' times are "clearly closer" for an engine only when the gain's
  95% interval (resampling the 8 meetings, both views together, 10,000 draws) lies wholly
  above zero, the gain is at least 0.10 s, and neither starts alone nor ends alone is
  clearly worse.
- **Items:** the 16 AMI meeting excerpts of the accuracy set (8 meetings, headset mix
  and distant microphone, 480 s each), tuning items. Reference times are the AMI manual
  annotations 1.6.1. No other language on hand has reference times beyond sets kept
  for evaluation only, so the figures are English only.
- **How:** the engine on Metal with the app's defaults, read by Dusty's own reader;
  captions made by both rules from the same text, so every comparison is paired. A
  caption's start counts only when its first counted token matches the reference, and
  its end only when its last one does.

| Model | Boundaries | Today | With the words' times | Gain (95%) | Clearly closer? |
| --- | --- | --- | --- | --- | --- |
| Whisper Small | 3,047 | 0.344 s | 0.345 s | -0.002 (-0.051 to +0.025) | No |
| Whisper Large v3 Turbo | 3,595 | 0.779 s | 0.709 s | +0.070 (+0.032 to +0.110) | No: under 0.10 s |

- Whisper's segments are short (median about 4.5 s), and 59% to 66% of caption edges
  are the same under both rules: a segment's first and last edges, where its times and
  its words' times agree. The rules differ only inside a segment.
- Tiny and Medium were not measured; they keep today's rule.

## Decision

1. **Captions keep letter timing for every Whisper model.** No Whisper caption changes.
2. **`Transcript.caption_times`**, "letters" by default. An engine may set "words" only
   where its words' times were measured clearly closer by the rule above. Then each
   caption keeps its text and starts at the start of the first of its words and ends at
   the end of the last of them (`_word_cues`).
   - Times are held inside the segment, in order: a caption never starts before the one
     before it, and its end is never before its start nor after the next caption's start.
   - A segment whose words lack a start, or whose words do not spell its text, keeps
     letter timing whole. An end without a time takes the start.
   - A name before the text (SRT) is skipped when finding the first of its words.
3. **Words in JSON are a choice, off by default:** "Words with times in JSON", under
   Advanced, usable when JSON is chosen. Off, the file is byte for byte as before. On,
   each segment gets `"words"`: a list of objects with `text` (without the engine's
   leading space), `start` and `end` (seconds, to the millisecond, or null where the
   engine gave none), and `confidence` only where it is measured.
   - It is a choice because it makes files about ten times larger (Whisper on the 16
     excerpts: about 106 KB per hour of audio without, about 1.1 MB with).
   - The choice is saved in settings and queues only while on, so both are as before
     without it.
4. **`Transcript.confidence_measured`**, true by default. An engine that gives all its
   words the same fixed value sets it false, and then `confidence` is left out, so a fixed
   value is never written as if it were measured.
5. **`schema_version` stays 1.** `words` is an optional field of schema 1, as the
   extensions' fields are. The number changes only when a field gets a new name, is
   removed or changes meaning. A reader of schema 1 reads every file, with or without words.

## Consequences

- Whisper's SRT, VTT and JSON are unchanged, and so is every file Dusty 1.2.0 wrote
  that the tests compare against: their words carry no times, so they keep letter timing (tested), and JSON words are off.
- Large v3 Turbo's captions are the furthest from the speech (mean 0.78 s, median
  0.31 s), held back by its segment edges, not by the rule inside a segment. A later
  look may read whether the engine's DTW token times or the voice detector's speech
  edges could tighten them; nothing is started.
- No new dependency, built program or download.
