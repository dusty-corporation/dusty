"""Generate a draft Inno Setup 6 script from the bundled model trust anchor."""

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dusty import __version__  # noqa: E402
from dusty.app import messages as M  # noqa: E402
from dusty.app.model_manager import format_size  # noqa: E402
from dusty.models import load_manifest  # noqa: E402
from tools.installer_notices import runtime_notices  # noqa: E402
from tools.release_version import versions  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def pascal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


# The installer identity of Dusty; another build may pass its own.
INSTALLER_APP_ID = "{7B3110E8-7983-41AC-A0ED-F6EB13DBB72A}"
INSTALLER_APP_NAME = "Dusty"
INSTALLER_FILE_PREFIX = "Dusty"


def generate(
    output: Path,
    bundle: Path,
    *,
    app_id: str = INSTALLER_APP_ID,
    app_name: str = INSTALLER_APP_NAME,
    file_prefix: str = INSTALLER_FILE_PREFIX,
) -> Path:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*", file_prefix):
        raise ValueError("The installer file prefix may hold letters, digits and single hyphens")
    # The app name also names the shortcuts, so it must be a plain file name.
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*(?: [A-Za-z0-9]+)*", app_name):
        raise ValueError("The installer app name may hold letters, digits and single spaces")
    manifest = load_manifest(bundle / "resources/models.json")
    raw = json.loads((bundle / "resources/models.json").read_text(encoding="utf-8"))
    output.mkdir(parents=True, exist_ok=True)
    license_text = (
        "DUSTY: APACHE LICENSE 2.0\n\n"
        + (ROOT / "LICENSE").read_text(encoding="utf-8")
        + "\n\nDUSTY NOTICE\n\n"
        + (ROOT / "NOTICE").read_text(encoding="utf-8")
        + "\n\nMICROSOFT DISTRIBUTABLE CODE: PROTECTIVE END-USER TERMS\n"
        "The following terms apply to Microsoft's runtime components only. They do not "
        "restrict rights under the Apache or LGPL licenses for other components.\n\n"
        + (ROOT / "packaging/licenses/microsoft/runtime-eula.txt").read_text(encoding="utf-8")
        + "\n\nINNO SETUP (INSTALLER RUNTIME)\n\n"
        + (ROOT / "packaging/licenses/inno/license.txt").read_text(encoding="utf-8")
        + "\n\nTHIRD-PARTY NOTICES\n\n"
        + runtime_notices(bundle)
    )
    (output / "LICENSE.txt").write_text(license_text, encoding="utf-8", newline="\n")
    (output / "DUSTY-LICENSE.txt").write_text(
        (ROOT / "LICENSE").read_text(encoding="utf-8")
        + "\n\n"
        + (ROOT / "NOTICE").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (output / "MICROSOFT-LICENSE.txt").write_bytes(
        (ROOT / "packaging/licenses/microsoft/runtime-eula.txt").read_bytes()
    )
    (output / "THIRD_PARTY_NOTICES.md").write_text(
        runtime_notices(bundle), encoding="utf-8", newline="\n"
    )
    setup_models = []
    for index, (key, model) in enumerate(manifest.models.items()):
        label = f"{M.MODEL_TECHNICAL[key]} ({format_size(model.size_bytes)})"
        detail = (
            pascal(M.MODEL_QUALITY[key])
            + " + #13#10 + "
            + pascal(f"{M.MANAGER_HEADERS[1]}: {M.MODEL_BEST_FOR[key]}")
            + " + #13#10 + "
            + pascal(M.MODEL_NOTE[key])
        )
        recommended = label.replace(
            M.MODEL_TECHNICAL[key], M.RECOMMENDED.format(name=M.MODEL_TECHNICAL[key]), 1
        )
        setup_models += [
            f"  ModelIds[{index}] := {pascal(key)};",
            f"  ModelBytes[{index}] := {model.size_bytes};",
            f"  ModelNames[{index}] := {pascal(M.MODEL_TECHNICAL[key])};",
            f"  ModelFiles[{index}] := {pascal(model.file_name)};",
            f"  ModelLabels[{index}] := {pascal(label)};",
            f"  ModelRecommendedLabels[{index}] := {pascal(recommended)};",
            f"  ModelDetails[{index}] := {detail};",
            f"  AddModelRow({index});",
        ]
    from tools.helper_programs import load_programs, load_ready_made_programs

    # Add-on helper programs, then each add-on ready-made program's executables as the bundle
    # holds them under bin/<folder> (check_bundle has matched them to their Windows pins
    # before the installer is made). Public Dusty has neither.
    crash_names = [program.name + ".exe" for program in load_programs(ROOT)] + [
        path.name
        for program in load_ready_made_programs(ROOT)
        for path in sorted((bundle / "bin" / program.folder).glob("*.exe"))
    ]
    template = (ROOT / "installer/dusty.iss.template").read_text(encoding="utf-8")
    template = template.replace(
        "@@WIZARD_CODE@@", (ROOT / "installer/wizard.iss").read_text(encoding="utf-8")
    )
    consent_cases = []
    download_cases = []
    already_cases = []
    for mask in range(1, 1 << (len(manifest.models) + 1)):
        chosen = [
            (key, item) for i, (key, item) in enumerate(manifest.models.items()) if mask & (1 << i)
        ]
        voice = bool(mask & (1 << len(manifest.models)))
        names = [M.MODEL_TECHNICAL[key] for key, _ in chosen] + ([M.VOICE_MODEL] if voice else [])
        total = sum(item.size_bytes for _, item in chosen)
        if voice:
            total += raw["vad"][0]["size_bytes"]
        consent = M.DOWNLOAD_CONFIRM.format(names=M.join_names(names), size=format_size(total))
        consent_cases.append(f"    {mask}: Result := {pascal(consent)};")
        heading = (
            M.INSTALLER["DownloadHeading"]
            .replace("%1", M.join_names(names))
            .replace("%2", format_size(total))
        )
        download_cases.append(f"    {mask}: Result := {pascal(heading)};")
        if mask < (1 << len(manifest.models)):
            already = M.INSTALLER["AlreadyDownloaded"].replace(
                "%1", M.join_names([*names, M.VOICE_MODEL])
            )
            already_cases.append(f"    {mask}: Result := {pascal(already)};")
    release_tag = os.environ.get("DUSTY_RELEASE_TAG", "")
    if release_tag:
        package, display_version, numeric_version = versions(release_tag)
        if __version__ != package:
            raise ValueError("Release package version does not match its tag")
    else:
        _, display_version, numeric_version = versions("v" + __version__)
    values = {
        "VERSION": display_version,
        "NUMERIC_VERSION": numeric_version,
        "BUNDLE": str(bundle.resolve()),
        "MODEL_COUNT": str(len(manifest.models)),
        "MODEL_SETUP": "\n".join(setup_models),
        "VAD_BYTES": str(raw["vad"][0]["size_bytes"]),
        "VAD_FILE": raw["vad"][0]["file_name"],
        "VOICE_NAME": M.VOICE_MODEL,
        "VOICE_DESCRIPTION": pascal(
            M.INSTALLER["VoiceIncluded"].replace("%1", format_size(raw["vad"][0]["size_bytes"]))
        ),
        "WELCOME_DESCRIPTION": M.INSTALLER["WelcomeDescription"],
        "REVIEW_MODELS_SIZE": format_size(1_400_000_000),
        "ZERO_SIZE": format_size(0),
        "RECOMMENDED_SUFFIX": M.RECOMMENDED.format(name=""),
        "MODEL_REVIEW": M.MODEL_REVIEW,
        "MIN_RAM": str(raw["models"][0]["recommended_min_ram_gb"] * 1_000_000_000),
        "CONSENT_CASES": "\n".join(consent_cases),
        "DOWNLOAD_CASES": "\n".join(download_cases),
        "ALREADY_CASES": "\n".join(already_cases),
        "VOICE_BIT": str(1 << len(manifest.models)),
        "MESSAGES": "\n".join(f"{key}={value}" for key, value in M.INSTALLER.items()),
        "INNO_LICENSE": str(ROOT / "packaging/licenses/inno/license.txt"),
        "INSTALLER_NOTICES": str((output / "THIRD_PARTY_NOTICES.md").resolve()),
        "JEDI_SOURCE": str((output / "installer-jedi-source.zip").resolve()),
        # Add-on programs are excluded from Windows Error Reporting like the five Dusty
        # programs (tools/helper_programs.py); public Dusty has none.
        "EXTRA_CRASH_NAMES": "".join(
            f"\n    {5 + index}: Result := {pascal(name)};"
            for index, name in enumerate(crash_names)
        ),
        "LAST_CRASH_INDEX": str(4 + len(crash_names)),
        # Inno Setup reads a leading "{" as a constant, so the id's own is doubled.
        "INSTALLER_APP_ID": "{" + app_id if app_id.startswith("{") else app_id,
        "INSTALLER_APP_NAME": app_name,
        # Another app name replaces Dusty's own shortcuts on install, so an upgrade
        # from Dusty leaves one of each; Dusty's installer has none of these lines.
        "INSTALLER_OLD_SHORTCUTS": ""
        if app_name == INSTALLER_APP_NAME
        else (
            "\n[InstallDelete]\n"
            f'Type: files; Name: "{{userprograms}}\\{INSTALLER_APP_NAME}.lnk"\n'
            f'Type: files; Name: "{{userdesktop}}\\{INSTALLER_APP_NAME}.lnk"\n'
        ),
        "INSTALLER_FILE_PREFIX": file_prefix,
    }
    for key, value in values.items():
        template = template.replace("@@" + key + "@@", value)
    script = output / "dusty.iss"
    script.write_text(template, encoding="utf-8", newline="\r\n")
    (output / "inputs.json").write_text(
        json.dumps(
            {
                "manifest_sha256": hashlib.sha256(
                    (bundle / "resources/models.json").read_bytes()
                ).hexdigest(),
                "license_sha256": hashlib.sha256((output / "LICENSE.txt").read_bytes()).hexdigest(),
                "inno_version": "6.7.3",
                "draft_only": True,
                "version": display_version,
                "numeric_version": numeric_version,
            },
            indent=2,
        ),
        encoding="utf-8",
        newline="\n",
    )
    return script


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=ROOT / "dist/Dusty")
    parser.add_argument("--output", type=Path, default=ROOT / "build/installer")
    parser.add_argument(
        "--app-id", default=INSTALLER_APP_ID, help="installer identity (default: Dusty's)"
    )
    parser.add_argument("--app-name", default=INSTALLER_APP_NAME, help="installed app name")
    parser.add_argument(
        "--file-prefix", default=INSTALLER_FILE_PREFIX, help="installer file name prefix"
    )
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT):
        raise ValueError("Installer output must stay in the repository")
    print(
        generate(
            output,
            args.bundle.resolve(),
            app_id=args.app_id,
            app_name=args.app_name,
            file_prefix=args.file_prefix,
        )
    )


if __name__ == "__main__":
    main()
