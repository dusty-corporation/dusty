# Extension points

`src/dusty/extensions/__init__.py` lists what an extension can add to Dusty.
With no extension installed, every list is empty and Dusty behaves exactly as
Dusty 1.2.0 did. Byte for byte, that means it writes the same outputs, saved
queues and settings. `tests/unit/test_output_goldens.py` checks this against
files made from the 1.2.0 source.

## Loading

An extension is the one package named `EXTENSION_PACKAGE`. `loaded()` imports
it once and calls its `register(extensions)`. If the package is not
installed, Dusty runs with no extensions. Any other import error is raised.

`active()` returns the extensions Dusty uses. Tests choose others with
`use(...)`, and `use(Extensions())` is Dusty without any.

## Points

| Point | Shared code that uses it | When empty |
| --- | --- | --- |
| `options`: check boxes in Options, each with at most one list of values (`Choice`) under it, and usable only while the option it `requires`, if any, is on and while no option that `excludes` it is on | `app/window.py` (form, settings, summary, start rules), `core/types.py` (`BatchOptions.extension_options`), `queue/storage.py`, `queue/coordinator.py` (`StageInput.extension_options`), `devcli.py` (one `--key` flag for each box) | No box, no list, no settings key, no saved queue key, no flag |
| `stages`: steps after transcription, before the outputs are written | `queue/coordinator.py` | Transcripts go straight to export, as in 1.2.0 |
| `engines`: another engine that transcribes a job instead of Whisper while its option is on | `queue/coordinator.py` (`_engine`, `_engine_transcript`), `app/window.py` (`_rules`: English only, no prompt) | Whisper transcribes every job, as in 1.2.0 |
| `decorations`: paragraph and caption labels, extra JSON fields | `queue/outputs.py`, `export/formats.py` | No labels, no extra fields |
| `actions`: context menu entries for a finished file of this session | `app/window.py` (context menu, double click), `queue/outputs.py` (`rewrite_outputs`) | No extra menu entry |
| `models`: extra model files, each with its own catalog file in `resources` | `models/catalog.py`, `models/registry.py` (`extra_path`), `app/model_manager.py`, `app/workers.py`, `dusty_fetch/downloader.py`, the app builds | The model manager lists the 1.2.0 models only |
| `helpers`: extension programs, started like the engine | `runtime_paths.py` (`resolve_helper_command`), `platform/process.py` (`approved_executable`) | Only the 1.2.0 programs may be started |
| `engine_hints`: a prompt for the engine while an option is on, for some languages, when the user gave no hints | `queue/coordinator.py` (`engine_prompt`), `engine/whisper.py` (`carry_prompt`) | The engine gets the user's prompt as in 1.2.0 |
| `about`: lines About shows after the version | `app/window.py` (`show_about`), `app/dialogs.py` (`AboutDialog`) | About is as in 1.2.0 |
| `commands`: Help menu entries | `app/window.py` (menus) | The Help menu is as in 1.2.0 |
| `name`: the name in the window's title and heading | `app/window.py` | The window says Dusty, as in 1.2.0 |
| `data_files`: names of files an extension keeps at the top of Dusty's data folder | `installer_cleanup.py` (`cleanup`, for the Windows uninstaller and the Mac's Remove Dusty data) | Cleanup deletes only Dusty's own files |
| `log_lines` and `log_reasons`: the shapes of the lines an extension logs, and the failure codes of its stages and engines | `privacy/logging.py` (`RedactionFilter`, through `extensions.log_rules`), `queue/coordinator.py` (its stage and engine lines) | The log keeps exactly Dusty's own lines |

## Rules for extensions

- A stage gets the job's WAV, the transcript, its verified model, the thread
  count, cancel, progress and the batch's extension options. It returns a transcript. Values it adds go in
  `annotations` on segments and on the transcript, never in new fields of the
  shared types.
- A stage that fails raises `StageFailed` with a fixed reason: a code from
  `log_reasons` (or one of the log's own, such as `model_missing`), never paths
  or text, and a helper program's `exit_code` if it has one. The file is still saved without what the stage adds, and the list
  shows the stage's `failed` text. If `cancelled` is set, the file is
  cancelled instead.
- A stage may list `messages`: pairs of a reason and a fixed text. When it
  fails with a reason it registered, the list shows that text instead of
  `failed`, exactly as registered, with nothing filled in. Any other reason
  shows `failed`. The log names only the reason. Its texts go in `texts` like
  every other text it shows.
- Files a stage leaves in the job's owned work folder are listed in
  `work_files`, so cleanup removes them.
- An engine (`Engine`) is chosen by its option, which names its model. It is
  used only to transcribe: a translation always goes to Whisper, and the
  engine gets no prompt or hints. `EngineInput` gives it the job's WAV, its
  owned work folder with `record` for the plain file names it writes there
  (removed with the job's other work files), its verified model, the verified
  voice detection model, whether the job runs on the graphics card, the thread
  count, the duration, cancel and progress. It returns the transcript.
- Whisper is never lost to an engine. If the engine's model or the voice
  detection model is missing or damaged, or the engine raises `StageFailed` or
  any other exception (logged as `out_of_memory`, `os_error` or `unexpected`,
  never by its name or text),
  Whisper transcribes the job as without the extension and the list shows
  the engine's `failed` text; the log names only the fixed reason. A
  `StageFailed` marked `cancelled` cancels the file.
- An engine marked `english_only` makes Options act as for an English-only
  Whisper model while its option is on: the language is English and cannot be
  changed, translation is unavailable, and the prompt field is disabled.
- An engine's programs are started like the engine: by full path, from the
  app's bin folder or as helpers, through `platform/process.py`. Their output
  is read as UTF-8 by name, never in the locale's encoding.
- An option's `unsupported` text may be a function: Options asks it again on
  every refresh, so the reason can change while Dusty runs.
- Settings and saved queues hold the keys of extension options under
  `extension_options`, only while an option is on, so an extension key can
  never collide with a core setting. A saved queue that names an option not
  installed or not supported here loads with that option off, and a stage
  whose option is not supported never runs.
- An option may `require` another option's key: its box, and its list, are
  usable only while that option is on, a batch holds it only then, a saved
  queue keeps it only with that option, and its stage, if any, runs only then.
  Settings keep the box as the user left it.
- An option may name, in `excludes`, other options' keys or their lists'
  keys. While it is on, a named option's box and list, or a named list alone,
  are disabled, a batch holds none of them, a saved queue drops them, and a
  named option's stage, if any, is skipped. Settings keep them as the user
  left them, so they come back when the option is turned off. Whether the
  excluding option is on is read without following exclusions. An option may not
  exclude itself, the option it requires, or an option that excludes it: such a
  box would stay disabled while checked, so Dusty refuses the extension. A stage that
  reads an excluded value still gets the batch's options as they are, so a
  batch from the command line can hold both.
- An option's `Choice` is a list under its box, enabled while the box is on;
  its first value is the default. A value other than the default is held among
  `extension_options` as `key=value`: in settings whether the box is on or
  not, in a batch only while the box is on. A saved queue keeps it only with
  its option and only for a value the list has. `extensions.chosen` reads it,
  for a stage from `StageInput.extension_options`.
- An extension model's catalog file has schema version 1, `"kind":
  "extension"` and one `models` entry. Its file name matches `dusty-*.onnx`,
  or `dusty-*.bin` for an engine's GGML model. The downloader accepts those
  names only from such a file; the bundled manifest takes `ggml-*.bin` files
  only, as in 1.2.0. The model is verified by size
  and SHA-256 like every other model.
- An extension model may instead be bundled. Its catalog entry then has no
  `url` and a `bundled` block: its title, license, copyright, source, and a
  folder of the resources folder holding its license texts. The app ships the
  file next to its catalog file, and the registry checks its size and SHA-256
  there before first use. The model manager does not list it, so nothing
  downloads or removes it, and the window offers no download when it is
  missing. Both app builds copy it and its license texts, refuse a file that
  differs from the catalog, and list it in the third-party notices. Without an
  extension, the builds still refuse every model file.
- The license gates approve a few licenses for data only (`DATA_ONLY` in
  `tools/check_licenses.py`, today CC-BY-4.0), never for program code: such a
  license asks for credit and is not meant for software. A bundled model is data
  in both inventories, and passes only with every license text it lists kept in
  the build.
- `Job.transcript` is kept in memory for actions only when a stage added
  annotations.
- The log keeps an extension's lines only as it registered them (ADR 0040,
  amendment of 2026-11-24). Its stages' and engines' option keys may appear in
  the coordinator's lines, with a reason from `log_reasons` or the log's own
  codes. Each line of its own is a `LogLine`: `job_id=`, then fixed keys, each
  with a `LogValue` (a whole number, a decimal number, or one of fixed codes).
  The rules are read once when the extension loads; what it adds later is not
  logged. A key or code that breaks the character rules is ignored, and so is
  its line. A guard test in the add-ons' tests fails for any logger
  call in `src` the filter would drop.
- A file an extension keeps in Dusty's data folder is named in `data_files`:
  one plain file name at the top of the folder, never a path. The Windows
  uninstaller and the Mac's Remove Dusty data then delete it with Dusty's own
  files, whether models are kept or not. Any other file the extension leaves
  there is an unknown file: it is kept, and the removal reports data kept. A
  Dusty without the extension does not know its files either.

## Helper programs in the app builds

`tools/helper_programs.py` reads `packaging/addons/programs.json` if it
exists. Public Dusty has no such file, so it builds, checks and installs
exactly the programs of 1.2.0. Each entry in the file describes one helper
program:

- its PyInstaller entry and module;
- its excludes, and the modules the GUI must leave out because only the
  program uses them;
- files to drop from its bundle;
- required and forbidden modules;
- a later macOS it may need;
- its smoke test module;
- its pinned Mac license texts and notice rows;
- Windows files whose version resource names Microsoft but which are not
  Microsoft's runtime, each allowed by its exact SHA-256 (`vendor_pes`);
- compiler runtimes that its Windows files link statically, such as the GCC
  runtime under its runtime library exception (`static_runtimes`). The license
  gate allows such a license only for those files, each by its exact SHA-256,
  and only with the runtime's license text in the bundle, also by exact
  SHA-256 (`tools/static_runtimes.py`).

| Build file | What it does with each program |
| --- | --- |
| `packaging/dusty.spec`, `packaging/dusty-macos.spec` | A separate analysis and onedir, like dusty-fetch. The GUI analysis fails when public Dusty's GUI holds an add-on module, or any GUI holds a program's own modules. |
| `tools/build_macos_app.py` | Places it in `Contents/Helpers/<name>`, moves its data to `Contents/Resources/<name>`, and signs it as a bootloader. A program with a later macOS is left out of the app's minimum. |
| `tools/check_macos_bundle.py` | Checks its modules, macOS, runtime guard and unused files. Fails on add-on modules in a public GUI, and on helper folders it does not know. |
| `tools/macos_notices.py`, `tools/check_licenses.py` | Stage and verify its pinned texts under `licenses/macos/addons/`, and add its notice rows. |
| `tools/check_bundle.py`, `tools/check_bundle_version.py`, `tools/inventory_bundle.py` | Windows: console subsystem, offline dependencies, version and inventory. |
| `installer/generate_iss.py`, `tools/wer_observer.py`, `tools/test_installer.ps1`, `tools/offline_failure_diagnostics.ps1` | Windows Error Reporting exclusions after the five Dusty programs. |
| `tools/check_helper_programs.py` (CI) | Runs its smoke test and, on Windows, the offline PE import check. |

### Ready-made programs

The same file may also list ready-made programs under `ready_made`. Each one is a
fixed set of files that an add-on has already built, pinned by size and
SHA-256 in its own pins file (under `packaging/addons/`). The pins file names
the files per platform. Each entry gives:

- the program's name and its folder under the bin folder, which may not be
  one of the app's own folders (`cpu`, `metal`, `vulkan`, `ffmpeg`,
  `lifeline`);
- its pins file;
- its pinned license texts and notice rows;
- its smoke commands (`smoke`, at least one): a pinned program's name, with
  `.exe` added on Windows, and its arguments. Each must exit 0 when started from
  the built app's bin folder, so a broken library path fails the build check.

Public Dusty lists none, so its builds are exactly those of 1.2.0.

| Build file | What it does with each ready-made program |
| --- | --- |
| `tools/build_macos_app.py` | `--program-files <name>=<folder>` gives the folder of its files. Each pinned file must be there with its size and SHA-256, and is placed at `<bin>/<folder>/<file>` and recorded in the build manifest like the app's own programs. A program with no pins for macOS, or no folder given, stops the build. |
| `tools/check_macos_bundle.py` | The bin folder holds the app's own folders and each program's folder only. A program's folder holds exactly its pinned files, each recorded from a source with its pinned SHA-256. |
| `tools/macos_notices.py`, `tools/check_licenses.py` | Attribute its files to its notice rows, and stage and verify its pinned texts under `licenses/macos/addons/`. |
| `tools/check_helper_programs.py` | Runs each smoke command from `<bin>/<folder>` in the built Mac app or Windows bundle; any other exit, or a program not pinned for the platform, fails the check. |
| `tools/build_bundle.py` | Windows: `--program-files <name>=<folder>` gives the folder of its files, `build/bin/<folder>` when none is given. Each pinned file must be there with its size and SHA-256, and is copied to `bin/<folder>/<file>`. A program with no pins for Windows, or a folder given for no such program, stops the build. |
| `tools/check_bundle.py` | Windows: the bin folder holds the app's own folders and each program's folder only. A program's folder holds exactly its pinned files, each with its pinned SHA-256. A program with no pins for Windows is a finding. |
| `tools/inventory_bundle.py` | Windows: attributes its files to its notice rows, versioned by the source commit of its Windows pins. |

The Windows installer copies the whole bundle, so a program's folder needs no
change there. `installer/generate_iss.py` excludes each `.exe` in a program's
`bin/<folder>` from Windows Error Reporting, after Dusty's own five programs and
the helper programs, as it does for those. The bundle check has matched that
folder to its Windows pins before the installer is made.

## Goldens

`tools/make_output_goldens.py` makes the goldens from a source tree. They were
made once from the 1.2.0 source (49f698e):

```bash
python tools/make_output_goldens.py --src <1.2.0 checkout>/src --resources <1.2.0 checkout>/resources --out tests/fixtures/goldens-1.2.0
```

Each DOCX entry carries the time it was written, so DOCX files are compared
entry by entry. Every other file is compared byte for byte.

A saved queue writes each file location with the separator of the computer, as
1.2.0 did, so `tests/fixtures/goldens-1.2.0/win32/queue.json` was made from the
1.2.0 source on Windows, with the same command. The settings scenario fixes the
default thread count at 4, because the default follows the computer's cores. On
Windows the settings file and all 40 outputs then match the goldens made on the
Mac, byte for byte (DOCX entry by entry).
