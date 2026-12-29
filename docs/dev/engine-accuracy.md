# Engine accuracy: words wrong on a fixed public set

`tools/accuracy_check.py` measures how many words Dusty's engine gets wrong on a fixed
set of public recordings, per model and backend, so that an engine or model change can
be judged against a recorded baseline.

## What the figures are, and are not

- **A regression baseline on tuning items, not a figure for the public.** Every item of
  version 1 was used for tuning in our earlier measurements.
  A figure to publish needs items never used for tuning; that is a later decision.
- **English only.** A French or Persian set needs a new public source and the Owner's
  decision.
- **480 second excerpts.** Faults that build up over a long recording, such as long
  repetition loops, cannot show here.
- **Local only.** It needs models, the engine and hours of audio, so it is never part of
  the light pull request job. It runs on the Mac, and on the PC at a PC round; each
  computer has its own baseline, never mixed with another's.

## The set, version 1

25 items, about 3.4 hours, listed with their pins in `tools/accuracy-sources.json`:

| Collection | Source | Terms | Items | Length |
| --- | --- | --- | --- | --- |
| meeting, headset | AMI Meeting Corpus, headset mix, University of Edinburgh | CC BY 4.0 | 8 | 8 x 480 s |
| meeting, distant | AMI Meeting Corpus, first array microphone, the same 8 excerpts | CC BY 4.0 | 8 | 8 x 480 s |
| conversation | Edinburgh International Accents of English Corpus (EdAcc) v1.0 | CC BY-SA 4.0 | 8 | 8 x 480 s |
| read | "The Swineherd", H. C. Andersen, read by Phil Chenevert for LibriVox | public domain in the US | 1 | 660 s |

- References are each source's own: AMI's manual annotations 1.6.1 (timed, by the corpus
  team), EdAcc's text for each segment, and the Project Gutenberg text of the chapter with the
  scored spans already beside the fixture in `tests/fixtures/audio/bench`.
- Both views of one meeting are one group, so the 95% range resamples them together.
- Nothing from the AMI or EdAcc recordings is committed: no audio, no reference text, no
  excerpt. They stay on the developer's computer. Only the LibriVox chapter, already a
  test fixture, is in Git.
- Left out on purpose: sets held for evaluation only; SBCSAE (its no-derivatives
  licence); the Mandarin sets (English first).

## Getting the files: a hand step

The tool opens no network connection. Put the files in one data folder by hand, from
each publisher's own page:

1. **AMI.** From the AMI Corpus pages of the University of Edinburgh
   (https://groups.inf.ed.ac.uk/ami/corpus/), place in `DATA/ami/`:
   - `ES2002c`, `ES2008c`, `ES2011c`, `IB4003`, `IN1005`, `IN1008`, `IS1007c` and
     `TS3005c`, each as `<meeting>.Mix-Headset.wav` and `<meeting>.Array1-01.wav`;
   - the manual annotations `ami_public_manual_1.6.1.zip`.
2. **EdAcc.** From the University of Edinburgh's DataShare page
   (https://datashare.ed.ac.uk/handle/10283/8983), get `edacc_v1.0.tar.gz`
   (5,916,732,170 bytes, SHA-256 `428e5b5d...b61b`, pinned in full under `archives`) and
   extract it into `DATA/edacc/`, so that `DATA/edacc/edacc_v1.0/` holds `data`, `dev`
   and `test`.
3. **LibriVox.** Nothing to do: the chapter is in the repository.

The tool holds every file it reads to its pinned size and SHA-256 before use, and names a
missing or different file without its folder.

## What runs

For each item, the tool uses Dusty's own calls, with the app's default settings
(automatic language, transcription, the default thread count, Skip long silences off,
no hints), but without the app's language step described below. With
`--skip-long-silences` it sets that one option on, and the engine gets the voice
detection model as the app's queue gives it:

1. Decode the whole source file with Dusty's FFmpeg call, as the app decodes.
2. Cut the excerpt from the decoded 16 kHz audio.
3. Give it to Dusty's engine call (`run_whisper`) for the chosen model and backend,
   with automatic language: the engine detects the language itself on the excerpt.
4. Read the engine's output with Dusty's own reader (`parse_whisper_json`).

The app's queue also does these four steps, but keeps the timings of words only in a
work folder that it removes. So the tool calls the same shared functions rather than
the whole queue.

**What the app now does besides, and the tool does not.** Since ADR 0049, when the
language is automatic, the model is not English-only, Skip long silences is off and the
audio is longer than 30 seconds, the app's queue first finds the language at the first
speech and gives the engine that language. Every item of this set meets those
conditions for the four models that are not English-only. The tool does not take that
step: it gives the engine the excerpt with automatic language, as the app did before
ADR 0049. So:

- the count of items taken for another language than English is the engine's own
  detection on the excerpt, not what the app now does;
- a change in the app's language step cannot show in these figures;
- when ADR 0049's step was measured on this set (Turbo and Small on Metal, Skip long
  silences off), each scored the same with the step as without it: 17.03% and 23.60%
  of words wrong, with no item different except in processing seconds.

## How a score is made

The clean-up rule is the one our earlier engine measurements used (its raw form; numbers
are not rewritten), and is the same on both sides:

- remove markup spans: `( )`, `[ ]`, `< >`, `{ }` and `/.../`;
- lower case, curly apostrophes made plain, `( ) [ ]` removed;
- take each stretch of `a-z`, `0-9`, `'` and `-`, stripping `'` and `-` at both ends;
- leave out fillers (um, uh, uhm, umm, uhh, er, erm, ah) and listener sounds (mm,
  mm-hmm, mmhmm, mhm, mm-hm, hmm, hm, mm-mm, uh-huh).

References are the source's pieces wholly inside the excerpt. The engine's words count
when their midpoint lies between the first reference start and the last reference end
(for the read chapter, inside one of its scored spans). An edit-distance alignment gives
substituted, dropped and added words; ties go to a substitution, then a dropped one,
then an added one.

**One difference from the earlier measurements, on purpose.** When Dusty's reader gives
a segment no usable times for its words (its tokens and text disagree), the earlier
scoring lost that segment's text, and it counted as dropped. The tool keeps the text,
timed by the segment, and counts it per item as `fallback_words`. On the earlier
measurements' kept outputs no segment was affected (checked 1 December 2026).

The port was proven before use: scoring words the earlier measurements kept, on the 24
AMI and EdAcc items, gave their recorded counts on 24 of 24 items.

**An earlier measurement ran Whisper with Skip long silences on**, over its own excerpts
and engine build; the app's default, and this tool's default, is off. Its figures are set
beside the tool's figures with the option on only as a described comparison on the items
the two sets share, never as a gate.

## Measuring, noise and the regression rule

```bash
python -m tools.accuracy_check measure --data DATA --model large-v3-turbo-q8_0 --backend metal --out turbo-1.json
```

```bash
python -m tools.accuracy_check noise turbo-1.json turbo-2.json turbo-3.json
```

```bash
python -m tools.accuracy_check baseline turbo-baseline.json turbo-1.json turbo-2.json turbo-3.json
```

```bash
python -m tools.accuracy_check summarize new.json --against turbo-baseline.json
```

```bash
python -m tools.accuracy_check beside turbo-off.json turbo-on.json
```

- **Models:** the app's five, tiny, small, small.en, medium and large-v3-turbo-q8_0.
  Backends: metal on the Mac, vulkan on the PC, cpu on either.
- **Noise first.** Three identical measurements of a model on one backend. The noise is
  the largest gap in pooled words wrong between any two of them.
- **The tolerance** is the larger of twice the noise and 0.10 points. `baseline` writes
  it into a new baseline record (the first measurement, the noise, the tolerance and
  each measurement's pooled figure) before any comparison; it never overwrites a record,
  and no record is edited by hand.
- **Two settings, two baselines.** The baseline holds Skip long silences off (the
  default) and, for Turbo and Small on Metal, on as well. The rule applies to each
  setting against its own baseline, never across them. `beside` shows off and on side
  by side (words wrong, dropped and added words): the trade between repetition with
  the option off and lost quiet speech with it on.
- **The gate is one-sided:** pooled words wrong more than the tolerance above the
  baseline (same model, backend, set and setting) fails.
- **Plain warnings, not failures:** a gain larger than the tolerance (as likely a
  scoring slip as a win), and dropped words alone rising by more than the tolerance.
- **A record** holds counts only per item: reference words, substituted, dropped,
  added, fallback words, audio and processing seconds, the language the engine detected,
  its group and collection. Beside
  them: the model's and engine's SHA-256, the backend, the settings, and the hash of the
  pinned set. No recognised text, reference text or folder names. `summarize`
  recomputes every figure from the counts alone.
- **Reported:** pooled words wrong for all items, for each collection, and for both
  meeting views together, each with a 95% range over groups; substituted, dropped and
  added apart; the number of items the engine took for another language than English
  (such an excerpt scores near 100% wrong and is a language fault, not a recognition
  one); minutes per hour of audio; and the largest resident memory of the engine's
  processes. Windows has no record of that peak in Python's standard library, so it is
  absent from Windows records.

## Later, when the PM says so

A named follow-up, not started: add PriMock57 (consultations), HarperValleyBank
(telephone calls) and ICSI (meetings), all CC BY 4.0 and on the Mac already, once
version 1's baseline exists. Each needs its own reference reader and its own review of
the references.

A second named follow-up, not started: the tool takes the app's language step of ADR
0049 before the engine call, as the app's queue does, with new baselines for every
model and setting, since the present ones were measured without it.
