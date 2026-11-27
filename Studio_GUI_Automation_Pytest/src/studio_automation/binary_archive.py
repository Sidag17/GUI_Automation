"""Copy built .s37 binaries into a board/toolchain/app layout."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from .configuration import BINARY_PATH, V6_WORKSPACE_PATH


_TOOLCHAIN_FROM_BUILD_FOLDER = {
    "cmake_gcc": "gcc",
    "cmake_llvm": "llvm",
    "cmake_iar": "iar",
    "gcc": "gcc",
    "llvm": "llvm",
    "iar": "iar",
}

_NUMERIC_SUFFIX = re.compile(r"_\d+$")
_NON_SLUG = re.compile(r"[^a-z0-9]+")


def resolve_workspace_root(workspace_path=None) -> Path:
    """Return the Simplicity Studio v6 workspace root (projects / builds)."""
    if workspace_path:
        return Path(workspace_path)
    return Path(V6_WORKSPACE_PATH)


def resolve_binary_root(binary_path=None) -> Path:
    """Return the configured .s37 archive root (binary_path setting)."""
    if binary_path:
        return Path(binary_path)
    return Path(BINARY_PATH)


def toolchain_from_build_folder(build_folder) -> str:
    """Map cmake_gcc / cmake_llvm (etc.) to a short toolchain folder name."""
    key = str(build_folder or "").strip().lower().replace("\\", "/").split("/")[0]
    if key in _TOOLCHAIN_FROM_BUILD_FOLDER:
        return _TOOLCHAIN_FROM_BUILD_FOLDER[key]
    if "llvm" in key:
        return "llvm"
    if "iar" in key:
        return "iar"
    if "gcc" in key:
        return "gcc"
    raise ValueError(
        f"Cannot derive toolchain folder from build_folder={build_folder!r}"
    )


def resolve_build_folder_for_archive(build_folder=None, compiler=None) -> str:
    """
    Resolve a build_folder usable for binary/VCOM archive paths.

    Mode B (runtest_only / ubai) often omits build_folder; fall back to
    ubai.compiler / compiler (gcc|llvm|iar) → cmake_<compiler>, else cmake_gcc.
    """
    bf = str(build_folder or "").strip()
    if bf:
        return bf

    comp = str(compiler or "").strip().lower()
    if comp in {"gcc", "llvm", "iar"}:
        return f"cmake_{comp}"
    if "llvm" in comp:
        return "cmake_llvm"
    if "iar" in comp:
        return "cmake_iar"
    if "gcc" in comp:
        return "cmake_gcc"
    return "cmake_gcc"


def normalize_board_folder(board) -> str:
    """Normalize board label used as the top-level archive folder."""
    value = str(board or "").strip().upper().replace(" ", "")
    if not value:
        raise ValueError("board is required to archive the .s37 binary")
    return value


def normalize_application_folder(application=None, project_dir=None) -> str:
    """
    Build a stable application folder name.

    Prefer the project directory name with a trailing _N suffix removed
    (e.g. aiml_soc_blink_efr32_3 -> aiml_soc_blink_efr32).
    """
    if project_dir is not None:
        name = Path(project_dir).name.strip()
        if name:
            return _NUMERIC_SUFFIX.sub("", name)

    text = str(application or "").strip().lower()
    if not text:
        raise ValueError(
            "application or project_dir is required to archive the .s37 binary"
        )

    # "AI/ML - SoC Blink EFR32" -> aiml_soc_blink_efr32
    text = text.replace("ai/ml", "aiml").replace("ai-ml", "aiml")
    slug = _NON_SLUG.sub("_", text).strip("_")
    return slug or "application"


def s37_search_relative_dirs(build_folder=None):
    """Return relative output folders to search for *.s37."""
    folders = []
    if build_folder:
        key = str(build_folder).strip().replace("\\", "/").split("/")[0]
        folders.extend(
            [
                ("Binaries", key, "default_config"),
                (key, "build", "base"),
            ]
        )

    # Always include both common Studio layouts as fallbacks.
    for key in ("cmake_gcc", "cmake_llvm"):
        folders.extend(
            [
                ("Binaries", key, "default_config"),
                (key, "build", "base"),
            ]
        )

    # Preserve order, drop duplicates.
    seen = set()
    unique = []
    for parts in folders:
        if parts not in seen:
            seen.add(parts)
            unique.append(parts)
    return unique


def iter_project_dirs(workspace_root, project_hint=None):
    """Yield project directories under the workspace, newest first."""
    root = Path(workspace_root)
    if not root.exists():
        return []

    hint = (project_hint or "").strip().lower()
    matches = []
    try:
        children = list(root.iterdir())
    except OSError:
        return []

    for path in children:
        if not path.is_dir():
            continue
        # Skip configured archive / log roots under the workspace.
        name_l = path.name.lower()
        if name_l in {"binaries", "vcom_logs"}:
            continue
        if hint and hint not in name_l:
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0
        matches.append((mtime, path))

    matches.sort(key=lambda item: item[0], reverse=True)
    return [path for _, path in matches]


def _project_dir_from_s37(s37_file: Path):
    """Infer project root from common Studio binary layouts."""
    parts = {p.lower() for p in s37_file.parts}
    # .../<project>/cmake_*/build/base/*.s37
    if "build" in parts and "base" in {s37_file.parent.name.lower()}:
        return s37_file.parents[2]
    # .../<project>/Binaries/cmake_*/default_config/*.s37
    if "binaries" in parts:
        return s37_file.parents[2]
    return s37_file.parent


def find_s37_binary(
    workspace_path=None,
    build_folder=None,
    project_hint=None,
    s37_path=None,
):
    """
    Locate a *.s37 file.

    Returns (s37_path, project_dir) or (None, None).
    """
    if s37_path:
        path = Path(s37_path)
        if path.is_file():
            return path, _project_dir_from_s37(path)
        return None, None

    workspace = resolve_workspace_root(workspace_path)
    relative_dirs = s37_search_relative_dirs(build_folder)

    for project_dir in iter_project_dirs(workspace, project_hint=project_hint):
        for parts in relative_dirs:
            binary_dir = project_dir.joinpath(*parts)
            if not binary_dir.exists():
                continue
            try:
                s37_files = sorted(
                    binary_dir.glob("*.s37"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
            except OSError:
                continue
            if s37_files:
                return s37_files[0], project_dir

    return None, None


def archive_s37_binary(
    board,
    build_folder,
    application=None,
    project_hint=None,
    s37_path=None,
    project_dir=None,
    workspace_path=None,
    binary_path=None,
):
    """
    Copy the newest matching .s37 into:

      <binary_path>/<board>/<gcc|llvm>/<application>/<file>.s37

    Source .s37 is found under the Studio v6 workspace (project build output).
    Returns the destination Path.
    """
    workspace = resolve_workspace_root(workspace_path)
    archive_root = resolve_binary_root(binary_path)

    found_s37, found_project_dir = find_s37_binary(
        workspace_path=workspace,
        build_folder=build_folder,
        project_hint=project_hint,
        s37_path=s37_path,
    )
    if found_s37 is None:
        raise RuntimeError(
            "Cannot archive .s37: no binary found under "
            f"{workspace} for build_folder={build_folder!r}"
        )

    board_folder = normalize_board_folder(board)
    toolchain = toolchain_from_build_folder(build_folder)
    app_folder = normalize_application_folder(
        application=application,
        project_dir=project_dir or found_project_dir,
    )

    dest_dir = archive_root / board_folder / toolchain / app_folder
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / found_s37.name

    shutil.copy2(found_s37, dest_path)

    print("Archived .s37 binary:")
    print(f"  source: {found_s37}")
    print(f"  dest:   {dest_path}")
    return dest_path
