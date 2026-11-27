"""YAML-driven pytest test-matrix loader."""

from pathlib import Path

import yaml

from .binary_resolve import normalize_binary_source, normalize_mode


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MATRIX_FILE = PROJECT_ROOT / "config" / "test_matrix.yaml"

REQUIRED_FIELDS_FULL = (
    "name",
    "board",
    "application",
    "target_ide",
    "build_folder",
)

REQUIRED_FIELDS_RUNTEST_ONLY = (
    "name",
    "board",
    "application",
)

# Supported build verification targets.
SUPPORTED_BUILD_IDE_PREFIXES = (
    "cmake",
    "vs code",
    "vscode",
)


def _normalize_ide(value: str) -> str:
    return str(value or "").strip().lower()


def _truthy_use_ip(value, default=True) -> bool:
    if value is None:
        return bool(default)
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "on"}:
        return True
    if text in {"0", "false", "no", "n", "off"}:
        return False
    return bool(default)


def validate_case(case, index):
    try:
        mode = normalize_mode(case)
    except ValueError as error:
        raise ValueError(
            f"Test case #{index} ({case.get('name', '<unnamed>')}): {error}"
        ) from error
    case["mode"] = mode

    required = (
        REQUIRED_FIELDS_FULL if mode == "full" else REQUIRED_FIELDS_RUNTEST_ONLY
    )
    missing = [field for field in required if not case.get(field)]
    if missing:
        raise ValueError(
            f"Test case #{index} ({case.get('name', '<unnamed>')}) "
            f"is missing required field(s): {', '.join(missing)}"
        )

    if mode == "full":
        ide = _normalize_ide(case["target_ide"])
        if not any(
            ide.startswith(prefix) for prefix in SUPPORTED_BUILD_IDE_PREFIXES
        ):
            raise ValueError(
                f"Test case #{index} ({case['name']}): "
                f"target_ide '{case['target_ide']}' is not supported for "
                f"build verification. Use 'CMake (GCC/IAR/LLVM)' or "
                f"'VS Code (GCC)' / 'VS Code (LLVM)'."
            )

    try:
        case["binary_source"] = normalize_binary_source(case, mode=mode)
    except ValueError as error:
        raise ValueError(
            f"Test case #{index} ({case['name']}): {error}"
        ) from error

    if case["binary_source"] == "local":
        if not str(case.get("local_binary_path") or "").strip():
            raise ValueError(
                f"Test case #{index} ({case['name']}): "
                "binary_source=local requires local_binary_path."
            )

    if case["binary_source"] == "ubai":
        ubai = case.get("ubai") or {}
        if not isinstance(ubai, dict):
            raise ValueError(
                f"Test case #{index} ({case['name']}): "
                "ubai must be a mapping of filters."
            )
        if not str(ubai.get("build_number") or "").strip():
            raise ValueError(
                f"Test case #{index} ({case['name']}): "
                "binary_source=ubai requires ubai.build_number."
            )

    # Default connection mode for runTest cases is IP (legacy YAML).
    if "use_ip" not in case:
        case["use_ip"] = True
    else:
        case["use_ip"] = _truthy_use_ip(case.get("use_ip"), default=True)

    if case.get("runTest"):
        use_ip = bool(case["use_ip"])
        adapter_ip = str(case.get("adapter_ip") or "").strip()
        options = str(case.get("commander_options") or "").strip()
        serialno = str(case.get("serialno") or "").strip()
        options_l = options.lower()

        if use_ip:
            has_ip = bool(adapter_ip) or ("--ip" in options_l)
            if not has_ip:
                raise ValueError(
                    f"Test case #{index} ({case['name']}): "
                    "use_ip=true requires adapter_ip or "
                    "commander_options with --ip."
                )
        else:
            # USB mode: serialno optional (auto-detect by board); IP ignored.
            if not serialno and "--serialno" not in options_l:
                board = str(case.get("board") or "").strip()
                if not board:
                    raise ValueError(
                        f"Test case #{index} ({case['name']}): "
                        "use_ip=false requires serialno or board for "
                        "USB auto-detect."
                    )

    if mode == "runtest_only" and not case.get("runTest"):
        raise ValueError(
            f"Test case #{index} ({case['name']}): "
            "mode=runtest_only requires runTest=true."
        )

    return case


def load_test_cases(matrix_file=None):
    path = Path(matrix_file) if matrix_file else DEFAULT_MATRIX_FILE

    with path.open("r", encoding="utf-8") as handle:
        config = yaml.safe_load(handle) or {}

    cases = config.get("test_cases", [])
    enabled_cases = []

    for index, case in enumerate(cases, start=1):
        if not case.get("enabled", True):
            continue

        enabled_cases.append(validate_case(case, index))

    if not enabled_cases:
        raise ValueError(
            f"No enabled test cases were found in: {path}"
        )

    return enabled_cases
