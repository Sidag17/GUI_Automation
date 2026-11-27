"""Save captured VCOM console text under board/toolchain/app layout."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .binary_archive import (
    normalize_application_folder,
    normalize_board_folder,
    toolchain_from_build_folder,
)
from .configuration import VCOM_PATH


def resolve_vcom_root(vcom_path=None) -> Path:
    """Return the configured VCOM logs root directory."""
    if vcom_path:
        return Path(vcom_path)
    return Path(VCOM_PATH)


def vcom_log_dir(
    board,
    build_folder,
    application=None,
    project_dir=None,
    project_hint=None,
    vcom_path=None,
) -> Path:
    """
    Return:

      <vcom_path>/<board>/<gcc|llvm>/<app>/

    Parent root comes from settings studio.vcom_path.
    Prefer project_hint (Mode B) so app folder matches UBAI binary layout.
    """
    root = resolve_vcom_root(vcom_path)
    board_folder = normalize_board_folder(board)
    toolchain = toolchain_from_build_folder(build_folder)
    app_folder = normalize_application_folder(
        application=project_hint or application,
        project_dir=project_dir if not project_hint else None,
    )
    return root / board_folder / toolchain / app_folder


def save_vcom_log(
    text,
    board,
    build_folder,
    application=None,
    project_dir=None,
    project_hint=None,
    vcom_path=None,
    filename="vcom.log",
):
    """
    Write captured VCOM text to:

      <vcom_path>/<board>/<gcc|llvm>/<app>/vcom.log

    Returns the destination Path.
    """
    dest_dir = vcom_log_dir(
        board=board,
        build_folder=build_folder,
        application=application,
        project_dir=project_dir,
        project_hint=project_hint,
        vcom_path=vcom_path,
    )
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / filename

    header = (
        f"# VCOM capture saved {datetime.now().isoformat(timespec='seconds')}\n"
        f"# board={board}\n"
        f"# build_folder={build_folder}\n"
        f"# application={application}\n"
        f"{'=' * 70}\n"
    )
    body = text if text is not None else ""
    dest_path.write_text(header + body, encoding="utf-8", errors="replace")

    print("Saved VCOM log:")
    print(f"  dest: {dest_path}")
    return dest_path
