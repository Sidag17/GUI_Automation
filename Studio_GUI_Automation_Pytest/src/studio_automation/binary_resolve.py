"""Resolve Flash binary path for Mode A (build) / Mode B (local|ubai)."""

from __future__ import annotations

from pathlib import Path

from .ubai_client import resolve_ubai_binary


def normalize_mode(case: dict) -> str:
    mode = str(case.get("mode") or "full").strip().lower()
    if mode in {"full", "mode_a", "studio"}:
        return "full"
    if mode in {"runtest_only", "runtest", "mode_b", "commander_only"}:
        return "runtest_only"
    raise ValueError(
        f"Unknown mode {mode!r}. Use 'full' or 'runtest_only'."
    )


def normalize_binary_source(case: dict, mode: str | None = None) -> str:
    mode = mode or normalize_mode(case)
    source = str(case.get("binary_source") or "").strip().lower()
    if not source:
        source = "build" if mode == "full" else ""
    if source not in {"build", "local", "ubai"}:
        raise ValueError(
            f"binary_source must be build|local|ubai (got {source!r})"
        )
    if mode == "full" and source != "build":
        raise ValueError(
            "mode=full requires binary_source=build "
            f"(got binary_source={source!r})"
        )
    if mode == "runtest_only" and source == "build":
        raise ValueError(
            "mode=runtest_only cannot use binary_source=build; "
            "use local or ubai."
        )
    if mode == "runtest_only" and source not in {"local", "ubai"}:
        raise ValueError(
            "mode=runtest_only requires binary_source=local or ubai."
        )
    return source


def resolve_local_binary(case: dict) -> Path:
    path = Path(str(case.get("local_binary_path") or "").strip())
    if not str(path):
        raise ValueError(
            "binary_source=local requires local_binary_path in the test case."
        )
    if not path.is_file():
        raise RuntimeError(
            f"local_binary_path does not exist or is not a file: {path}"
        )
    if path.suffix.lower() != ".s37":
        raise RuntimeError(
            f"local_binary_path must be a .s37 file (got {path})"
        )
    return path.resolve()


def resolve_binary_for_case(case: dict, build_binary=None) -> Path:
    """
    Return the .s37 path to flash.

    - mode full / binary_source build → build_binary (archived path)
    - local → local_binary_path
    - ubai → download via UBAI filters
    """
    mode = normalize_mode(case)
    source = normalize_binary_source(case, mode=mode)
    print(f"Resolving binary: mode={mode} binary_source={source}")

    if source == "build":
        if not build_binary:
            raise RuntimeError(
                "binary_source=build requires a Studio/VS Code build .s37 path."
            )
        path = Path(str(build_binary))
        if not path.is_file():
            raise RuntimeError(f"Build binary not found: {path}")
        print("Binary (build):", path)
        return path.resolve()

    if source == "local":
        path = resolve_local_binary(case)
        print("Binary (local):", path)
        return path

    if source == "ubai":
        path = resolve_ubai_binary(case)
        print("Binary (ubai):", path)
        return path.resolve()

    raise RuntimeError(f"Unhandled binary_source={source!r}")
