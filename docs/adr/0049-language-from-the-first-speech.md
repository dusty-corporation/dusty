# 0049 - Find the language from the first speech

- Status: Accepted
- Date: 2026-12-01

## Context

- **How detection works:** with "Auto-detect language", the pinned whisper.cpp (d1be6fd)
  detects the language once per file. It runs one encoder pass on the first 30 seconds of
  the audio it is given (`whisper_full_with_state`, at offset 0), and decodes the whole
  file in that language.
- **What goes wrong:** a recording that opens with silence, room noise or talk before the
  meeting is often taken for another language. Two lists of public English recordings
  were used:
  - 16 AMI meeting views (8 meetings, a headset mix and a distant microphone each);
  - 8 EdAcc conversations.
  - On these 24 recordings, detection from each file's own start missed: Tiny 8, Small 8,
    Medium 5, Turbo 3. The answers were mostly Norwegian Nynorsk and, for Turbo, Japanese.
  - Every AMI miss had no speech in its first 30 s.
- **What a miss costs:** on the first 600 s of each missed recording, automatic detection
  against English forced added 10 to 196 points of words wrong.
  - Several transcripts were 100% wrong.
  - One file failed outright: ISSUE-067, fixed separately.
- **What the person sees:** the window never showed the detected language. They noticed
  only by reading the text.
- **Skip long silences already avoids it:** that option hands the engine only the detected
  speech, so the engine detects on the first 30 s of speech. But the option also changes
  the text in other ways.

## Decision

1. **A probe before transcription.** When the language is "Auto-detect language", the model
   is not English-only, Skip long silences is off and the file is longer than 30 s:
   - Dusty gives the shipped engine program the first 600 s of the decoded audio, with the
     shipped voice detector on: `-l auto -dl --vad -vm <silero>`.
   - The engine detects on the first 30 s of speech it finds there.
   - Dusty then runs the file in that language. Translate gets the same probe.
2. **The language is read from the engine's line** `auto-detected language: <code>`, not
   from its JSON. With no speech in the piece the engine skips detection, but its JSON
   still names English, the default. This was checked on a silent file and is tested.
3. **The probe never fails a file.**
   - If it fails, is stopped by its 300 s limit, is cancelled, finds no speech, or names a
     language Dusty does not offer, the file runs on automatic detection as before.
   - A user cancel during the probe cancels the file as before.
   - **Without the voice detection model** (missing or damaged), the language is found
     as before. With Skip long silences off, no step of a file needs that model, so the
     probe never asks for it.
   - **The probe is held to the transcription's own graphics checks**, through the same
     code: a GPU the engine cannot use, a failed Metal command even at exit code zero, or
     a backend other than the one asked for gives no language.
   - **When a transcription falls back from the graphics engine to the processor,** the
     language step is repeated on the processor first, whatever the first probe said.
   - The probe's output is read in memory and never logged. No new log line is added.
4. **The window:**
   - It says "Finding the language" while the probe runs.
   - After transcription it shows each file's language by name.
   - A finished file can be transcribed again, alone, in a language the person chooses. That
     choice is kept with the file in the saved queue.
   - For that one file, a setting to skip existing transcripts asks instead, so the click
     never does nothing. Overwrite, keep both and ask stay as they are.
   - Output files are unchanged: the JSON file and the Word header carry the code as before,
     and TXT, SRT and VTT do not show it.
5. **One piece, no setting.** The code can take more pieces, but one is shipped.

## Consequences

**Measured, before the build** (scripts on the staged natives, Metal unless stated; the
app-path proofs are in the pull request). Misses of 24:

| Model | Today | Probe on the first 600 s (shipped) | Three pieces | Vote over 5 stretches |
|---|---|---|---|---|
| Tiny | 8 | 3 | 0 | 0 |
| Small | 8 | 4 | 3 | 0 |
| Medium | 5 | 3 | 2 | 2 |
| Turbo | 3 | 0 | 0 | 0 |

- The processor gave the same language as Metal for every probe, Small and Turbo.
- **What remains with the probe:**
  - accents (IN1008, French);
  - talk before a meeting that the probe hears as speech (TS3005c, Dutch);
  - one accented conversation (EdAcc C28, Tagalog).
  - The language shown in the window, and the choice to transcribe again, are for these.
- **A remaining miss can cost more than before.** Small on IN1008's headset mix was taken
  for Nynorsk from the file's start, and is taken for French at the first speech. On the
  first 600 s, words wrong went from 28.88% to 99.85%; English forced scores 18.33%.
  - Every other missed recording measured (9 of 11) now scores what English forced scores.

**Cost of the probe per file,** model load included (the typical recording is 35 minutes,
the longest 56.9):

| Model, engine | Typical | Longest | With length |
|---|---|---|---|
| Small, Metal | 1.96 s | 1.96 s | flat |
| Small, processor | 2.33 s | 2.33 s | flat |
| Turbo, Metal | 3.01 s | 3.02 s | flat |
| Turbo, processor | 6.52 s | 6.54 s | flat |

- **Harm to other languages, measured by detection only:**
  - The set: 20 recordings held under permission for evaluation, 15 French and 5
    Mandarin, each a 480 s excerpt from its own start.
  - Tuning items first (13), then the second group once (7), with nothing changed between.
  - For all 4 models, no recording that today's detection takes for its own language was
    taken for another one with the probe.
  - Today's two misses were on one French item (Small and Medium). The probe fixed
    Small's; Medium's stayed.
  - A larger non-English set was then measured, on 2 and 3 December 2026, again by
    detection only: 143 French and Persian recordings, with all 4 models. 64 are read
    sentences put together to about 2 minutes (FLEURS, 22 French and 42 Persian), and 79
    are Wikimedia Commons recordings (30 French and 49 Persian).
    - **As they are** (572 results): 7 went from wrong to right and 2 from right to wrong.
      Both losses are Persian: a 107 s telephone interview with Medium, taken for English,
      and an 18.7 minute speech with Tiny, taken for Bengali. Small and Turbo never got
      worse, and no French result did.
    - **With 40 s of digital silence put in front of those 64** (256 results): detection
      from the file's start took every one for English, and the probe got every one right.
  - Only English, French, Persian and Mandarin have been measured, no other language.
  - The Owner decided on 2026-12-26 that this is enough for release.
- **The Persian test fixture** is 15 s long, so it is never probed and this change cannot
  touch it.
- **Windows:** the same code path, with the Windows processor and Vulkan engines. On
  2026-12-27 it passed on a Windows PC with the Vulkan engine and Small. All 51 test items
  got the same languages as on the Mac. A meeting taken for Nynorsk from its start was found
  to be English, and the app wrote it in English.

## Alternatives considered

- **The probe on the whole file** (`--vad` over everything). It gave the same language as
  the 600 s piece on all 96 model and recording pairs. But its cost grows with length,
  about 8.7 s per hour of audio: Small on Metal took 5.54 s typical and 8.69 s longest;
  Turbo on the processor took 10.36 s and 13.57 s.
- **Three pieces** (0 to 600 s, 600 to 1,200 s, 1,200 to 1,800 s), the most named
  language winning, with the first piece breaking ties. It cleared Tiny's misses, but
  only one of Small's four, for three times the cost: on Metal, Small typical 5.86 s and
  Turbo 9.02 s; on the processor, worked out from the one-piece cost, about 7.0 s and
  19.6 s. Not taken: one rule for every model is worth more than Tiny's gain.
- **A vote over five 30 s stretches,** each starting at the first detected speech at or
  after s0 + 120 k s (k = 0 to 4), with the largest mean probability winning. It cleared
  Small and Tiny (0 of 24). It is the better method, but it needs the detector's speech
  starts, which the shipped programs cannot give, so it needs a new engine interface
  under its own ADR. Not ordered.
- **Detection on a 30 s cut at the first speech** needs the same speech starts. On the 24
  it gave Tiny 1, Small 2, Medium 3, Turbo 0.
- **The computer's language as the default,** or preferring it. It is an Owner decision,
  with a real risk to people who record other languages. Not taken here.
- **Acting on a low probability alone.** Some misses are confident (Small's Welsh at 0.92
  on one excerpt). Not taken.
- **Changing the engine.** Detection's 30 s window, its offset 0 and the log-mel floor
  set by the whole input's loudest moment are the engine's. A patch was not needed.
