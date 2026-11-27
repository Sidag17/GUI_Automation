"""Load machine/runtime settings from config/settings.yaml.

Environment variables override YAML values for CI or developer-specific
installations without requiring repository changes.
"""

import os
from pathlib import Path

import yaml


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SETTINGS_FILE = PROJECT_ROOT / "config" / "settings.yaml"


def _load_settings_file():
    with SETTINGS_FILE.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


_SETTINGS_FILE_DATA = _load_settings_file()
_SETTINGS = _SETTINGS_FILE_DATA.get("studio", {}) or {}
_RASPI_AUDIO = _SETTINGS_FILE_DATA.get("raspi_audio_controller", {}) or {}
_UBAI = _SETTINGS_FILE_DATA.get("ubai", {}) or {}

_DEFAULT_COMMANDER_EXE = (
    r"C:\Users\svc_sqa_aiml\.silabs\slt\installs\archive"
    r"\Simplicity Commander\commander.exe"
)


def _discover_studio_exe() -> str:
    """Find the newest studio.exe under the local SLT installs tree."""
    roots = [
        Path.home() / ".silabs" / "slt" / "installs",
        Path(r"C:\SiliconLabs"),
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "SiliconLabs",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "SiliconLabs",
    ]

    matches = []
    for root in roots:
        if not root.exists():
            continue
        try:
            matches.extend(root.rglob("studio.exe"))
        except OSError:
            continue

    existing = [path for path in matches if path.is_file()]
    if not existing:
        return ""

    # Prefer the most recently modified install (handles SLT version bumps).
    existing.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    return str(existing[0])


def _resolve_studio_exe() -> str:
    env_value = os.getenv("SIMPLICITY_STUDIO_EXE", "").strip()
    if env_value and Path(env_value).is_file():
        return env_value

    yaml_value = str(_SETTINGS.get("executable") or "").strip()
    if yaml_value and Path(yaml_value).is_file():
        return yaml_value

    discovered = _discover_studio_exe()
    if discovered:
        return discovered

    # Keep an explicit configured path for clearer error messages even when
    # the file is missing (stale YAML / env after an SLT upgrade).
    return env_value or yaml_value


STUDIO_EXE = _resolve_studio_exe()

STUDIO_TITLE_REGEX = os.getenv(
    "SIMPLICITY_STUDIO_TITLE_REGEX",
    _SETTINGS.get("title_regex", r"^Simplicity Studio.*"),
)

STUDIO_START_TIMEOUT = int(
    os.getenv(
        "STUDIO_START_TIMEOUT",
        str(_SETTINGS.get("start_timeout_seconds", 120)),
    )
)

PAGE_LOAD_TIMEOUT = int(
    os.getenv(
        "PAGE_LOAD_TIMEOUT",
        str(_SETTINGS.get("page_load_timeout_seconds", 60)),
    )
)

BOARD_SEARCH_TIMEOUT = int(
    os.getenv(
        "BOARD_SEARCH_TIMEOUT",
        str(_SETTINGS.get("board_search_timeout_seconds", 60)),
    )
)

# Lab PC Simplicity Studio v6 project workspace (create/build projects).
_DEFAULT_V6_WORKSPACE = (
    r"C:\Users\svc_sqa_aiml\SimplicityStudio\v6_workspace"
)

V6_WORKSPACE_PATH = os.getenv(
    "SIMPLICITY_STUDIO_V6_WORKSPACE",
    str(_SETTINGS.get("v6_workspace", _DEFAULT_V6_WORKSPACE)),
).strip() or _DEFAULT_V6_WORKSPACE

# Archived .s37 root: <binary_path>/<board>/<gcc|llvm>/<application>/*.s37
_DEFAULT_BINARY_PATH = str(Path(V6_WORKSPACE_PATH) / "binaries")
BINARY_PATH = os.getenv(
    "SIMPLICITY_BINARY_PATH",
    str(_SETTINGS.get("binary_path", _DEFAULT_BINARY_PATH)),
).strip() or _DEFAULT_BINARY_PATH

# VCOM log root: <vcom_path>/<board>/<gcc|llvm>/<application>/vcom.log
_DEFAULT_VCOM_PATH = str(Path(V6_WORKSPACE_PATH) / "vcom_logs")
VCOM_PATH = os.getenv(
    "SIMPLICITY_VCOM_PATH",
    str(_SETTINGS.get("vcom_path", _DEFAULT_VCOM_PATH)),
).strip() or _DEFAULT_VCOM_PATH

VCOM_CAPTURE_SECONDS = int(
    os.getenv(
        "SIMPLICITY_VCOM_CAPTURE_SECONDS",
        str(_SETTINGS.get("vcom_capture_seconds", 20)),
    )
)

# --- Raspberry Pi audio (requires_audio apps) ---
RASPI_AUDIO_REMOTE = os.getenv(
    "SIMPLICITY_RASPI_AUDIO_REMOTE",
    str(_RASPI_AUDIO.get("remote", "")),
).strip()

RASPI_AUDIO_PORT = int(
    os.getenv(
        "SIMPLICITY_RASPI_AUDIO_PORT",
        str(_RASPI_AUDIO.get("port", 22)),
    )
)

RASPI_AUDIO_USERNAME = os.getenv(
    "SIMPLICITY_RASPI_AUDIO_USERNAME",
    str(_RASPI_AUDIO.get("username", "")),
).strip()

RASPI_AUDIO_PASSWORD = os.getenv(
    "SIMPLICITY_RASPI_AUDIO_PASSWORD",
    str(_RASPI_AUDIO.get("password", "")),
)

RASPI_AUDIO_PRIVATE_KEY = os.getenv(
    "SIMPLICITY_RASPI_AUDIO_PRIVATE_KEY",
    str(_RASPI_AUDIO.get("private_key_path", "") or ""),
).strip()

RASPI_AUDIO_LOCAL_DIR = os.getenv(
    "SIMPLICITY_RASPI_AUDIO_LOCAL_DIR",
    str(_RASPI_AUDIO.get("local_audio_dir", "common/audio")),
).strip() or "common/audio"

RASPI_AUDIO_REMOTE_DIR = os.getenv(
    "SIMPLICITY_RASPI_AUDIO_REMOTE_DIR",
    str(_RASPI_AUDIO.get("remote_audio_dir", "/tmp/audio")),
).strip() or "/tmp/audio"

RASPI_AUDIO_PLAY_CMD = os.getenv(
    "SIMPLICITY_RASPI_AUDIO_PLAY_CMD",
    str(_RASPI_AUDIO.get("play_cmd", "ffplay -nodisp -autoexit")),
).strip() or "ffplay -nodisp -autoexit"

RASPI_AUDIO_STOP_CMD = os.getenv(
    "SIMPLICITY_RASPI_AUDIO_STOP_CMD",
    str(_RASPI_AUDIO.get("stop_cmd", "pkill -9 ffplay")),
).strip() or "pkill -9 ffplay"

RASPI_AUDIO_ON_CAPTURE_SECONDS = int(
    os.getenv(
        "SIMPLICITY_RASPI_ON_CAPTURE_SECONDS",
        str(_RASPI_AUDIO.get("on_capture_seconds", 15)),
    )
)

RASPI_AUDIO_OFF_CAPTURE_SECONDS = int(
    os.getenv(
        "SIMPLICITY_RASPI_OFF_CAPTURE_SECONDS",
        str(_RASPI_AUDIO.get("off_capture_seconds", 15)),
    )
)

RASPI_AUDIO_SEQUENTIAL_OFF_CAPTURE_SECONDS = int(
    os.getenv(
        "SIMPLICITY_RASPI_SEQUENTIAL_OFF_CAPTURE_SECONDS",
        str(_RASPI_AUDIO.get("sequential_blink_off_capture_seconds", 20)),
    )
)


def _discover_commander_exe() -> str:
    """Find commander.exe under local SLT installs."""
    roots = [
        Path.home() / ".silabs" / "slt" / "installs",
        Path(r"C:\SiliconLabs"),
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "SiliconLabs",
    ]
    matches = []
    for root in roots:
        if not root.exists():
            continue
        try:
            matches.extend(root.rglob("commander.exe"))
        except OSError:
            continue
    existing = [path for path in matches if path.is_file()]
    if not existing:
        return ""
    existing.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    return str(existing[0])


def _resolve_commander_exe() -> str:
    env_value = os.getenv("SIMPLICITY_COMMANDER_EXE", "").strip()
    if env_value and Path(env_value).is_file():
        return env_value

    yaml_value = str(_SETTINGS.get("commander_exe") or "").strip()
    # Strip accidental surrounding quotes from YAML.
    if len(yaml_value) >= 2 and yaml_value[0] == yaml_value[-1] and yaml_value[0] in {'"', "'"}:
        yaml_value = yaml_value[1:-1]
    if yaml_value and Path(yaml_value).is_file():
        return yaml_value

    if Path(_DEFAULT_COMMANDER_EXE).is_file():
        return _DEFAULT_COMMANDER_EXE

    return _discover_commander_exe()


COMMANDER_EXE = _resolve_commander_exe()

# --- UBAI (Mode B binary_source=ubai) ---
UBAI_BASE_URL = os.getenv(
    "UBAI_BASE_URL",
    str(_UBAI.get("base_url", "") or ""),
).strip()

UBAI_API_TOKEN = os.getenv(
    "UBAI_API_TOKEN",
    str(_UBAI.get("api_token", "") or ""),
).strip()

UBAI_DOWNLOAD_ROOT = os.getenv(
    "UBAI_DOWNLOAD_ROOT",
    str(_UBAI.get("download_root", r"C:\1436\ubai")),
).strip() or r"C:\1436\ubai"

UBAI_DEFAULT_STACK = os.getenv(
    "UBAI_DEFAULT_STACK",
    str(_UBAI.get("default_stack", "AIML")),
).strip() or "AIML"

UBAI_DEFAULT_EXTENSION = os.getenv(
    "UBAI_DEFAULT_EXTENSION",
    str(_UBAI.get("default_extension", ".s37")),
).strip() or ".s37"

UBAI_SEARCH_PATH = os.getenv(
    "UBAI_SEARCH_PATH",
    str(_UBAI.get("search_path", "/api/artifacts/search")),
).strip() or "/api/artifacts/search"


def require_commander_exe() -> str:
    """Return a valid commander.exe path or raise a clear error."""
    if COMMANDER_EXE and Path(COMMANDER_EXE).is_file():
        return COMMANDER_EXE
    raise RuntimeError(
        "Simplicity Commander executable (commander.exe) was not found.\n"
        "Set SIMPLICITY_COMMANDER_EXE, update studio.commander_exe in "
        "config/settings.yaml, or install Commander under "
        "%USERPROFILE%\\.silabs\\slt\\installs."
    )


def require_studio_exe() -> str:
    """Return a valid Studio executable path or raise a clear error."""
    if STUDIO_EXE and Path(STUDIO_EXE).is_file():
        return STUDIO_EXE

    configured = STUDIO_EXE or "(not set)"
    raise RuntimeError(
        "Simplicity Studio executable was not found.\n"
        f"  Configured path: {configured}\n"
        "Set SIMPLICITY_STUDIO_EXE to a valid studio.exe, update "
        "studio.executable in config/settings.yaml, or install Studio "
        "under %USERPROFILE%\\.silabs\\slt\\installs."
    )
