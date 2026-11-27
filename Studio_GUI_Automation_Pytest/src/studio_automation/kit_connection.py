"""Resolve IP vs USB kit connection from YAML test-case fields."""

from __future__ import annotations

import re
import subprocess
from typing import Any

from .configuration import require_commander_exe


_IP_RE = re.compile(r"--ip\s+(\S+)", re.IGNORECASE)
_DEVICE_RE = re.compile(r"--device\s+(\S+)", re.IGNORECASE)
_SERIAL_OPT_RE = re.compile(r"--serialno\s+(\S+)", re.IGNORECASE)
_SERIAL_NUM_RE = re.compile(r"\b(\d{8,12})\b")
_IPV4_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")


def parse_device_from_options(commander_options=None) -> str:
    """Parse --device from commander_options; default Cortex-M4."""
    options = str(commander_options or "").strip()
    match = _DEVICE_RE.search(options)
    if match:
        return match.group(1).strip()
    return "Cortex-M4"


def parse_ip_from_options(commander_options=None, adapter_ip=None) -> str:
    """Prefer adapter_ip; else parse --ip from commander_options."""
    ip = str(adapter_ip or "").strip()
    if ip:
        return ip
    options = str(commander_options or "").strip()
    match = _IP_RE.search(options)
    if match:
        return match.group(1).strip()
    return ""


def parse_serial_from_options(commander_options=None, serialno=None) -> str:
    """Prefer serialno field; else parse --serialno from commander_options."""
    serial = str(serialno or "").strip()
    if serial:
        return serial
    options = str(commander_options or "").strip()
    match = _SERIAL_OPT_RE.search(options)
    if match:
        return match.group(1).strip()
    return ""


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


def board_token_matches(text: str, board: str) -> bool:
    """True when probe/info text refers to the YAML board (e.g. 2601B → BRD2601B)."""
    raw = str(board or "").strip()
    if not raw or not text:
        return False
    text_l = text.lower()
    board_l = raw.lower()
    compact = board_l.replace("brd", "").replace("-", "").replace("_", "")
    candidates = {
        board_l,
        f"brd{compact}",
        compact,
    }
    return any(token and token in text_l for token in candidates)


def _run_commander(args, timeout=60) -> subprocess.CompletedProcess:
    exe = require_commander_exe()
    cmd = [exe, *args]
    print("Commander probe:", " ".join(cmd))
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _combined_output(completed: subprocess.CompletedProcess) -> str:
    return f"{completed.stdout or ''}\n{completed.stderr or ''}"


def list_usb_adapter_serials() -> list[str]:
    """
    List USB adapter serial numbers via `commander adapter probe`.

    Parses common Commander probe output for serial-like integers.
    """
    completed = _run_commander(["adapter", "probe"])
    text = _combined_output(completed)
    serials = []
    seen = set()

    # Prefer lines that mention serial / usb.
    for line in text.splitlines():
        line_l = line.lower()
        if "serial" not in line_l and "usb" not in line_l and "j-link" not in line_l and "jlink" not in line_l:
            # Still accept bare probe lines that only print a serial.
            if not _SERIAL_NUM_RE.search(line):
                continue
        for match in _SERIAL_NUM_RE.finditer(line):
            serial = match.group(1)
            if serial in seen:
                continue
            # Skip IPv4 octets mistaken as serials (handled by length mostly).
            if _IPV4_RE.search(line) and "serial" not in line_l:
                continue
            seen.add(serial)
            serials.append(serial)

    if not serials:
        # Fallback: any long digit token in the whole probe output.
        for match in _SERIAL_NUM_RE.finditer(text):
            serial = match.group(1)
            if serial not in seen:
                seen.add(serial)
                serials.append(serial)

    print(f"USB adapter probe found {len(serials)} serial(s): {serials}")
    return serials


def probe_adapter_text(serialno: str) -> str:
    """Return combined device/adapter info text for one serial."""
    serial = str(serialno).strip()
    chunks = []
    for args in (
        ["adapter", "probe", "--serialno", serial],
        ["device", "info", "--serialno", serial],
    ):
        try:
            completed = _run_commander(args, timeout=45)
        except Exception as error:
            chunks.append(f"{args}: {error}")
            continue
        chunks.append(_combined_output(completed))
    return "\n".join(chunks)


def resolve_usb_serialno(board: str, serialno: str | None = None) -> str:
    """
    Resolve USB serialno for a board.

    - If serialno set → return it (caller still selects that USB row).
    - If empty → probe USB adapters and match board name; fail on 0 or >1 matches.
    """
    explicit = str(serialno or "").strip()
    if explicit:
        print(f"USB mode using YAML serialno: {explicit}")
        return explicit

    board_name = str(board or "").strip()
    if not board_name:
        raise RuntimeError(
            "use_ip=false with empty serialno requires board for USB auto-detect."
        )

    serials = list_usb_adapter_serials()
    if not serials:
        raise RuntimeError(
            "use_ip=false: no USB adapters found via 'commander adapter probe'. "
            f"Cannot match board {board_name!r}."
        )

    matches = []
    details = []
    for serial in serials:
        info = probe_adapter_text(serial)
        details.append((serial, info))
        if board_token_matches(info, board_name):
            matches.append(serial)
            print(f"USB serial {serial} matches board {board_name!r}")

    if not matches:
        preview = "\n---\n".join(
            f"serial={serial}\n{(info or '')[:800]}" for serial, info in details
        )
        raise RuntimeError(
            f"use_ip=false: no USB kit matched board {board_name!r}.\n"
            f"Probed serials: {serials}\n{preview}"
        )

    if len(matches) > 1:
        raise RuntimeError(
            f"use_ip=false: multiple USB kits matched board {board_name!r}: "
            f"{matches}. Set serialno in YAML to select the correct kit."
        )

    resolved = matches[0]
    print(f"USB auto-detected serialno={resolved} for board={board_name!r}")
    return resolved


def resolve_kit_connection(
    use_ip=None,
    adapter_ip=None,
    commander_options=None,
    serialno=None,
    board=None,
    auto_detect_usb: bool = True,
) -> dict[str, Any]:
    """
    Resolve connection mode for Flash / Reset / VCOM.

    Returns:
      {
        "mode": "ip" | "usb",
        "use_ip": bool,
        "adapter_ip": str | None,
        "serialno": str | None,
        "device": str,
        "board": str,
      }

    Never mixes modes: IP ignores serial; USB ignores adapter_ip.
    """
    ip_mode = _truthy_use_ip(use_ip, default=True)
    device = parse_device_from_options(commander_options)
    board_name = str(board or "").strip()

    if ip_mode:
        ip = parse_ip_from_options(
            commander_options=commander_options,
            adapter_ip=adapter_ip,
        )
        if not ip:
            raise ValueError(
                "use_ip=true requires adapter_ip or commander_options --ip"
            )
        return {
            "mode": "ip",
            "use_ip": True,
            "adapter_ip": ip,
            "serialno": None,
            "device": device,
            "board": board_name,
        }

    # USB mode — ignore adapter_ip / --ip.
    serial = parse_serial_from_options(
        commander_options=commander_options,
        serialno=serialno,
    )
    if not serial and auto_detect_usb:
        serial = resolve_usb_serialno(board=board_name, serialno="")
    if not serial:
        raise ValueError(
            "use_ip=false requires serialno (or auto-detect via board). "
            "adapter_ip is ignored in USB mode."
        )

    return {
        "mode": "usb",
        "use_ip": False,
        "adapter_ip": None,
        "serialno": serial,
        "device": device,
        "board": board_name,
    }


def resolve_kit_connection_from_case(case: dict, auto_detect_usb: bool = True) -> dict[str, Any]:
    """Resolve kit connection from a test_matrix case dict."""
    case = case or {}
    return resolve_kit_connection(
        use_ip=case.get("use_ip"),
        adapter_ip=case.get("adapter_ip"),
        commander_options=case.get("commander_options"),
        serialno=case.get("serialno"),
        board=case.get("board"),
        auto_detect_usb=auto_detect_usb,
    )
