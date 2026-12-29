# 0040 - Extension points

- Status: Proposed, for PM review
- Date: 2026-11-10

## Context

An optional feature had been built straight into shared code. It needed its
own field in batch options, a job status, segment and transcript fields,
rendering in every format, an option, a dialog and messages in the window, a
catalog section and downloader rule for its model, and resolvers for its
helper program. Even with the option off, saved queues and settings gained a
key for it.

Optional features must be removable from shared code. Dusty without them
must behave exactly as Dusty 1.2.0 did.

## Decision

1. `dusty.extensions` defines the extension points: options, stages after
   transcription, output decorations, actions on finished files, extra models
   and helper programs, plus the texts an extension shows.
   `docs/dev/extensions.md` lists the shared code that uses each point.
2. An extension is one package. It is imported statically, so the offline
   checks see exactly what is imported. If it is not installed, every list is
   empty. If it fails to import for any other reason, that is an error.
3. Shared types carry generic values only:
   - `BatchOptions.extension_options`, the keys of options that are on;
   - `JobStatus.PROCESSING`, with the stage's own status text;
   - `annotations` on segments and transcripts;
   - `Job.stage_status` and `Job.stage_failed`.

   Saved queues and settings hold `extension_options` only while an option is
   on, so no extension key can collide with a core setting. Options not
   installed or not supported on this computer load as off, and their stages
   never run.
4. Labels from decorations are rendered generically:
   - TXT and DOCX start a new paragraph where the label changes, with the label in bold;
   - SRT cues start with "label: ";
   - VTT uses the label as the cue voice;
   - JSON gets the fields the decoration returns.
5. An extension model has its own catalog file in the resources folder, marked
   `"kind": "extension"`. Its file name matches `dusty-*.onnx`, and the
   downloader accepts that name only from such a file, so the bundled manifest
   accepts what 1.2.0 accepted. It is verified by size and SHA-256 like every
   other model. A catalog file that is
   not there leaves its model out; a damaged one is an error.
6. Goldens made from the 1.2.0 source (49f698e) prove the second half of the
   context: every format through `write_outputs`, a saved queue and the
   window's settings. Dusty with no extensions must match them byte for byte,
   and outputs must still match with the extension present but off. DOCX
   entries carry the time they were written, in 1.2.0 too, so DOCX goldens are
   compared entry by entry.

## Consequences

- An optional feature registers through these points and leaves nothing of
  its own in shared app code; only the loader names its package.
- Helper programs reach the app builds through one optional file,
  `packaging/addons/programs.json`, read by `tools/helper_programs.py`.
  Without it, the specs, bundle checks, notices, installer and CI build and
  check exactly the programs of 1.2.0. A public build fails if its GUI holds
  an add-on module.
- `rewrite_outputs` and the in-memory `Job.transcript` and `Job.written` stay
  shared. They are a generic safe rewrite for an action.
- Tests of the extension points use a made-up extension, so they still run
  with the optional feature removed.

## Amendment 2026-11-11: About lines, Help commands, changing reasons

Three more points, each empty and inert in public Dusty:

- `about`: functions that return lines About shows after the version;
- `commands`: Help menu entries;
- an option's `unsupported` text may be a function, asked again on every
  refresh of Options.

## Amendment 2026-11-11: engine hints

`engine_hints` give the engine a prompt while an option is on, only for the
listed languages, only while the option is supported, and only when the user
gave no hints of their own. A hint may keep steering through the whole
recording (`--carry-initial-prompt`). If the user gave hints, the engine gets
exactly the user's prompt as in 1.2.0: carrying the user's hints with a hint's
text can start repetition loops. Neither text is ever logged. Without an
active hint, the engine gets exactly the arguments of 1.2.0.

## Amendment 2026-11-12: public Dusty's lock

Public Dusty's `uv.lock` is no longer pruned from dusty-dev's own lock. uv makes
it in dusty-dev from public Dusty's own `pyproject.toml`, and that file is the
one public Dusty gets. It is checked to equal Dusty 1.2.0's lock until a public
dependency changes on purpose, and to hold only packages that dusty-dev's lock
has, at the same versions and hashes.

## Amendment 2026-11-12: files in the data folder

`data_files` names files an extension keeps at the top of Dusty's data folder.
The Windows uninstaller and the Mac's Remove Dusty data delete them with
Dusty's own files, whether models are kept or not, so the removal reports
nothing kept when nothing else is left.

- Only one plain file name is accepted, never a path. Anything else is
  ignored, and its file is kept like any unknown file.
- If the extension cannot be loaded during cleanup, it names no file.
- A Dusty without the extension does not know these files: they stay, and the
  removal reports data kept.
- With nothing registered, cleanup deletes and keeps exactly what it did
  before.

## Amendment 2026-11-14: bundled extension models

An extension model can ship inside the app instead of being downloaded. Its
catalog entry has no `url` and a `bundled` block with its notice: title,
license, copyright, source, and the folder of its license texts.

- The file sits next to its catalog file in the app's resources. The registry
  checks its size and SHA-256 there before first use, as for every model, and
  a copy in the models folder is not used.
- The model manager does not list it, so nothing downloads or removes a file
  inside the app. If it is missing or damaged, the window says so and offers
  no download.
- Both app builds copy it and its license texts into the app's licenses
  folder, refuse a file whose size or SHA-256 differs from the catalog, and
  list it as its own component in the third-party notices. The bundle checks
  do the same on the built app.
- With no extension, the builds refuse every model file as before.
- Licenses for data only (amended 2026-11-20, approved by the Owner): a few licenses,
  today CC-BY-4.0, are approved for a data component such as a model file, never
  for program code. Such a license asks for credit and is not meant for
  software. Both gates require the component to be data and its license texts
  to be in the build. The general list of allowed licenses is unchanged.

## Amendment 2026-11-14: the window's name, and build names

- `name` is the name the window's title and heading show. Empty, as in public
  Dusty, keeps Dusty. The app's own name, identity and data folder do not
  change with it.
- Another build may name its disk image and installer files: the disk image
  tool takes a volume name and a file name prefix, and the installer script a
  file name prefix. Both default to Dusty's names, so public Dusty's files are
  named as before.
- The name also titles About and its version line, and the Help menu's About
  entry. The installer names its shortcuts after its app name, and replaces
  Dusty's own shortcuts on install when that name differs. The window smoke
  test takes the expected title. All of these keep Dusty's texts by default.

## Amendment 2026-11-15: a list under an option

- An option may carry one `Choice`: a list of values under its check box,
  enabled while the box is on, with its label, help, values and a summary
  for a value other than the first, which is the default.
- A chosen value is held among the extension options as `key=value`, so
  settings and saved queues need no new key: Dusty without the extension
  keeps such an entry as it is, and older saved queues load as before. A
  saved queue keeps the entry only with its option and a value the list has.
- A stage gets the batch's extension options in `StageInput`, to read the
  value with `extensions.chosen`.
- With no extension there is no list, and Options, settings, saved queues and
  stages are as before.

## Amendment 2026-11-15: an option that requires another

- An option may name another option's key in `requires`. Its box and its list
  are usable only while that option is on; a batch holds it only then; a saved
  queue keeps it only with that option; a stage of it runs only then. Settings
  keep the box as the user left it.
- With no extension, or no option that requires another, nothing changes.

## Amendment 2026-11-17: an engine slot

- An extension may add an `Engine` for an option: while that option is on,
  the engine transcribes the job instead of Whisper. It gets `EngineInput`
  (the job's WAV, its owned work folder and `record`, the option's verified
  model, the verified voice detection model, whether the job runs on the
  graphics card, threads, duration, cancel and progress) and returns the
  transcript. It is used only to transcribe, never to translate, and gets no
  prompt or hints.
- Whisper is the fallback, always. A missing or damaged engine model or voice
  detection model, or an engine failure (`StageFailed`, or any other exception,
  logged by its type only), gives Whisper's
  transcript as without the extension, with the engine's `failed` text in the
  list. A cancel cancels. A job is never lost to an engine. The engine's
  transcript says which backend it ran on; a graphics card job it finished on
  the processor is recorded and shown as a Whisper GPU fallback is.
- An `english_only` engine makes Options act as for an English-only Whisper
  model while its option is on: language English, no translation, no prompt.
  No new widget and no new text.
- An extension model's file name may now also be `dusty-*.bin` (a GGML model
  for an engine), still only from an extension's own catalog file; the bundled
  manifest keeps `ggml-*.bin` only.
- Whisper does not go through the slot. Its path in the coordinator is
  unchanged apart from indentation, and runs exactly as before whenever no
  engine is chosen. The two ways were weighed:
  - Whisper through the slot would have every job go through the hook, so none of
    public Dusty's code would run only with an extension. But it would move the
    published app's own transcription path (the GPU fallback, prompts and their carry, engine
    hints, translation) behind a new interface in the same change. A regression
    there reaches everyone who uses public Dusty, and its Windows release
    evidence would have to be redone.
  - Beside the slot, as chosen: in real use the slot runs only with an
    extension. A stand-in engine and a run with no extension, both in public
    Dusty's own tests, cover each side, so nothing in public Dusty is tested
    only by an extension's code.
  The slot is shaped so Whisper can move behind it later, in its own pull
  request, if that is wanted.
- With no engine registered, or its option off, nothing changes: public Dusty
  builds and runs from its own source alone, and its outputs are byte for
  byte as before (tests/unit/test_extensions.py, the engine tests).

## Amendment 2026-11-19: options that exclude others, and fixed failure texts

Two more points for extensions in general, each inert unless an extension uses
it:

- An option may name, in `excludes`, other options' keys or their lists'
  keys. While it is on, a named option's box and list, or a named list alone,
  are disabled, a batch holds none of them, a saved queue drops them, and a
  named option's stage does not run. Settings keep them as the user left them.
  Whether the excluding option is on is read without following exclusions, so
  two options cannot wait on each other. An option may not exclude itself, the
  option it requires, or an option that excludes it: each would leave a box
  disabled while checked, so the extension is refused like any other error of
  an installed extension. The field sits on the excluding
  option because a list belongs to its option: a field on the excluded side
  could not leave out a list without its box.
- A stage may list `messages`, pairs of a `StageFailed` reason and a fixed
  text. A failure with a registered reason shows that text in the list instead
  of the stage's `failed` text, exactly as registered. `StageFailed` still
  carries only a fixed reason, never text or file names, and an unregistered reason
  shows `failed`.
- With no extension, or none that uses them, Options, settings, saved queues
  and the failure line are as before.

## Amendment 2026-11-24: log lines

Found on the PC (test head e8cccff, 2026-11-22): the log's privacy filter
(`dusty.privacy.logging.RedactionFilter`) kept a message only if Dusty's own
fixed fields matched it whole. So it dropped every line that names an
extension's stage or engine: the coordinator's `engine=`, `engine_failed`,
`engine_skipped`, `stage=`, `stage_failed` and `stage_skipped` lines, and the
extensions' own lines. Tests read `caplog`, which sees records before the file
handler's filter, so they did not notice. The filter was too strict, not too
loose. The PM chose this design on 2026-11-24.

- **Two new points, empty in public Dusty.** `log_lines` holds the extension's
  own lines, each a `LogLine`. A line is `job_id=<the job's id>`, then fixed
  keys in order, each with a `LogValue`: a whole number, a decimal number, one
  of a fixed tuple of codes, or a number or one of the codes. Nothing else may
  follow. `log_reasons` holds the failure codes its stages and engines raise.
  An extension registers data only, never a pattern.
- **Shapes the coordinator logs for an extension.** `stage=` and `engine=` must
  equal an option key of a registered stage or engine. `reason=` must be one of
  the log's own codes or a registered one, then an optional
  `exit_code=<whole number>`. `backend=` is cpu, vulkan or metal, and seconds
  are decimal numbers.
- **The log's own codes:**
  - `model_missing` and `model_corrupt` for a missing or damaged model;
  - for an engine's exception that is not `StageFailed`, `out_of_memory`
    (MemoryError), `os_error` (OSError and its subclasses) or `unexpected`.
  An exception's name or text is never logged. `StageFailed` carries the
  code and, for a helper program, its `exit_code`.
- **Exact values.** A code value must be one of the registered tuple exactly; a
  well-formed value not in it is dropped. Numbers are digits only: a whole
  number may start with a minus, a decimal may not.
- **Fixed character rules.** Keys match `[a-z][a-z0-9_]{0,31}`, and codes and
  option keys `[a-z][a-z0-9_-]{0,31}`. A key, code or option key that breaks
  them is ignored, and so is a line holding one. So no space, path separator
  or dot can reach the log through an extension. The path check runs first, as
  before.
- **Frozen once.** `loaded()` copies the registrations into `LogRules` when the
  extension loads. What is added to its lists later is not seen. Before the
  extension has loaded, the log keeps only Dusty's own lines, and the filter
  never loads the extension itself. `use()` freezes a test's extensions the
  same way.
- **Public Dusty's log is unchanged.** With nothing registered, none of the
  new shapes can match. Dusty keeps and drops exactly the lines it did
  before.
- **A guard test** in the add-ons' tests reads every logger
  call and every `StageFailed` reason under `src`. With the add-ons registered,
  each message, built with sample values, must be kept, and each reason must
  be a code the log keeps.
