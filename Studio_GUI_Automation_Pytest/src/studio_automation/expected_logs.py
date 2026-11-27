"""Load expected VCOM validation strings keyed by matrix application name."""

from pathlib import Path

import yaml

from .configuration import PROJECT_ROOT

DEFAULT_EXPECTED_LOGS_FILE = PROJECT_ROOT / "config" / "application_expected_logs.yaml"


def _load_entries(path=None):
    file_path = Path(path) if path else DEFAULT_EXPECTED_LOGS_FILE
    with file_path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    entries = data.get("application_expected_logs", []) or []
    return [entry for entry in entries if isinstance(entry, dict)]


def _entry_for_application(application, path=None):
    name = str(application or "").strip()
    for entry in _load_entries(path=path):
        entry_name = str(entry.get("application") or "").strip()
        if entry_name == name:
            return entry
    return None


def load_expected_logs_map(path=None):
    """
    Return {application_name: [expected_strings...]}.

    Lookup must use the exact matrix `application` string.
    Includes requires_audio apps (validated after IP Pi playback or USB human on/off).
    """
    mapping = {}
    for entry in _load_entries(path=path):
        name = str(entry.get("application") or "").strip()
        logs = entry.get("expected_validation_logs") or []
        if not name or not logs:
            continue
        mapping[name] = [str(item) for item in logs]
    return mapping


def application_requires_audio(application, path=None):
    """True when the expected-logs entry sets requires_audio: true."""
    entry = _entry_for_application(application, path=path)
    if entry is None:
        return False
    return bool(entry.get("requires_audio"))


def application_uses_sequential_blink_audio(application, path=None):
    """
    True when off-capture should use the longer sequential-blink window.

    Set sequential_blink_audio: true on the expected-logs entry, or include
    'sequential' in the application name.
    """
    name = str(application or "").strip().lower()
    if "sequential" in name:
        return True
    entry = _entry_for_application(application, path=path)
    if entry is None:
        return False
    return bool(entry.get("sequential_blink_audio"))


def expected_logs_for_application(application, path=None):
    """
    Return expected log strings for a matrix application name.

    Raises KeyError when the application is missing from the YAML map.
    """
    name = str(application or "").strip()
    mapping = load_expected_logs_map(path=path)
    if name not in mapping:
        known = ", ".join(sorted(mapping)) or "(none)"
        raise KeyError(
            f"No expected_validation_logs for matrix application {name!r}. "
            f"Known applications: {known}"
        )
    return mapping[name]
