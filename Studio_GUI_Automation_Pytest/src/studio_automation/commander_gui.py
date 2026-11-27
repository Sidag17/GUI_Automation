"""Simplicity Commander GUI flash + CLI reset + VCOM capture/validate."""

from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path

from pywinauto import Desktop
from pywinauto.keyboard import send_keys

from .configuration import (
    RASPI_AUDIO_OFF_CAPTURE_SECONDS,
    RASPI_AUDIO_ON_CAPTURE_SECONDS,
    RASPI_AUDIO_SEQUENTIAL_OFF_CAPTURE_SECONDS,
    VCOM_CAPTURE_SECONDS,
    require_commander_exe,
)
from .expected_logs import (
    application_requires_audio,
    application_uses_sequential_blink_audio,
    expected_logs_for_application,
)
from .binary_archive import resolve_build_folder_for_archive
from .kit_connection import (
    parse_device_from_options,
    parse_ip_from_options,
    resolve_kit_connection,
)
from .raspi_audio import RaspiAudioController
from .uia_helpers import (
    UIA_TRANSIENT_ERRORS,
    element_name,
    element_type,
    is_usable,
)
from .vcom_archive import save_vcom_log


_IP_RE = re.compile(r"--ip\s+(\S+)", re.IGNORECASE)
_DEVICE_RE = re.compile(r"--device\s+(\S+)", re.IGNORECASE)
_IPV4_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")


def parse_commander_options(commander_options=None, adapter_ip=None):
    """
    Resolve adapter IP and device from YAML fields (IP mode helper).

    Prefer adapter_ip for IP; parse --device from commander_options.
    """
    ip = parse_ip_from_options(
        commander_options=commander_options,
        adapter_ip=adapter_ip,
    )
    device = parse_device_from_options(commander_options)
    if not ip:
        raise ValueError(
            "adapter_ip / commander_options did not provide an adapter IP"
        )
    return ip, device


class CommanderGuiActions:
    """GUI automation for Simplicity Commander flash + VCOM validation."""

    def __init_commander_state(self):
        if not hasattr(self, "commander_window_handle"):
            self.commander_window_handle = None

    def _is_commander_title(self, title):
        title_l = (title or "").strip().lower()
        return "simplicity commander" in title_l

    def _get_commander_window(self):
        self.__init_commander_state()
        desktop = Desktop(backend="uia")

        if self.commander_window_handle is not None:
            try:
                window = desktop.window(handle=self.commander_window_handle)
                if window.exists(timeout=1) and window.is_visible():
                    return window
            except UIA_TRANSIENT_ERRORS:
                self.commander_window_handle = None

        candidates = []
        for window in desktop.windows():
            try:
                if not window.is_visible():
                    continue
                title = (window.window_text() or "").strip()
                if self._is_commander_title(title):
                    candidates.append(window)
            except UIA_TRANSIENT_ERRORS:
                continue

        if not candidates:
            return None

        candidates.sort(
            key=lambda w: w.rectangle().width() * w.rectangle().height(),
            reverse=True,
        )
        chosen = candidates[0]
        self.commander_window_handle = chosen.handle
        return desktop.window(handle=chosen.handle)

    def _maximize_commander(self):
        """Focus and maximize Commander so toolbar controls are visible/usable."""
        commander = self._get_commander_window()
        if commander is None:
            return False

        print("Maximizing Simplicity Commander window...")
        try:
            wrapper = commander.wrapper_object()
        except UIA_TRANSIENT_ERRORS:
            wrapper = commander

        try:
            wrapper.set_focus()
        except UIA_TRANSIENT_ERRORS:
            pass
        time.sleep(0.2)

        maximized = False
        for method_name in ("maximize", "Maximize"):
            method = getattr(wrapper, method_name, None)
            if callable(method):
                try:
                    method()
                    maximized = True
                    break
                except Exception as error:
                    print("Commander maximize warning:", error)

        if not maximized:
            try:
                import win32con
                import win32gui

                handle = self.commander_window_handle
                if handle:
                    win32gui.ShowWindow(handle, win32con.SW_MAXIMIZE)
                    maximized = True
            except Exception as error:
                print("Commander ShowWindow maximize warning:", error)

        time.sleep(1.0)
        try:
            wrapper.set_focus()
        except UIA_TRANSIENT_ERRORS:
            pass
        print("Commander maximize done:", maximized)
        return maximized

    def _wait_for_commander(self, timeout=90):
        start = time.time()
        while time.time() - start < timeout:
            window = self._get_commander_window()
            if window is not None:
                try:
                    title = window.window_text()
                except UIA_TRANSIENT_ERRORS:
                    title = "Simplicity Commander"
                print("Simplicity Commander ready:", repr(title))
                self._maximize_commander()
                return self._get_commander_window() or window
            time.sleep(1)
        raise RuntimeError("Simplicity Commander did not open in time.")

    def _find_named_control(self, root, name_substrings, control_types=None):
        """Find first usable descendant whose name contains any substring."""
        wanted_types = None
        if control_types:
            wanted_types = {t.lower() for t in control_types}

        needles = [s.lower() for s in name_substrings]
        for element in root.descendants():
            try:
                name = element_name(element)
                if not name or not is_usable(element):
                    continue
                name_l = name.lower()
                if not any(needle in name_l for needle in needles):
                    continue
                ctype = element_type(element)
                if wanted_types and ctype.lower() not in wanted_types:
                    continue
                return element, name
            except UIA_TRANSIENT_ERRORS:
                continue
        return None, None

    def _is_left_si_panel_element(self, element):
        """Prefer controls in the VS Code left Silicon Labs sidebar."""
        try:
            rect = element.rectangle()
            if rect.width() <= 0 or rect.height() <= 0:
                return False
            # Activity bar + Si sidebar live on the left.
            if rect.left > 750:
                return False
            if rect.width() > 700:
                return False
            return True
        except UIA_TRANSIENT_ERRORS:
            return False

    def _find_simplicity_commander_tool(self, root):
        """
        Find the Tools → Simplicity Commander row in the Si sidebar.

        Prefer an exact/near-exact tool name so we do not match unrelated UI.
        """
        ranked = []
        for element in root.descendants():
            try:
                name = element_name(element)
                if not name or not is_usable(element):
                    continue
                if not self._is_left_si_panel_element(element):
                    continue

                name_l = name.lower().strip()
                # Exact tool label, or tree row that starts with it.
                if name_l == "simplicity commander":
                    score = 0
                elif name_l.startswith("simplicity commander"):
                    score = 1
                elif "simplicity commander" in name_l:
                    # Avoid matching long prose / notifications.
                    if len(name_l) > 60:
                        continue
                    score = 2
                else:
                    continue

                ctype = element_type(element)
                type_priority = {
                    "TreeItem": 0,
                    "ListItem": 1,
                    "Button": 2,
                    "Hyperlink": 3,
                    "Text": 4,
                    "MenuItem": 5,
                }
                if ctype not in type_priority:
                    continue

                ranked.append((score, type_priority[ctype], element, name))
            except UIA_TRANSIENT_ERRORS:
                continue

        if not ranked:
            return None, None
        ranked.sort(key=lambda item: (item[0], item[1]))
        return ranked[0][2], ranked[0][3]

    def _find_tools_section_header(self, root):
        """Find the Tools section header (not a random control containing 'tools')."""
        ranked = []
        for element in root.descendants():
            try:
                name = element_name(element)
                if not name or not is_usable(element):
                    continue
                if not self._is_left_si_panel_element(element):
                    continue

                name_l = name.lower().strip()
                if name_l in {"tools", "tools section", "tool"}:
                    score = 0
                elif name_l.startswith("tools") and len(name_l) <= 20:
                    score = 1
                else:
                    continue

                ctype = element_type(element)
                type_priority = {
                    "TreeItem": 0,
                    "Button": 1,
                    "Group": 2,
                    "Text": 3,
                    "ListItem": 4,
                }
                if ctype not in type_priority:
                    continue
                ranked.append((score, type_priority[ctype], element, name))
            except UIA_TRANSIENT_ERRORS:
                continue

        if not ranked:
            return None, None
        ranked.sort(key=lambda item: (item[0], item[1]))
        return ranked[0][2], ranked[0][3]

    def _expand_tools_section_if_needed(self, root):
        """
        Expand Tools only when Simplicity Commander is not visible.

        Do NOT click Tools when already expanded — that collapses it.
        """
        commander, _ = self._find_simplicity_commander_tool(root)
        if commander is not None:
            print("Tools already expanded (Simplicity Commander visible).")
            return False

        tools, tools_name = self._find_tools_section_header(root)
        if tools is None:
            print("Tools section header not found.")
            return False

        print("Expanding Tools section:", repr(tools_name))
        try:
            tools.click_input()
        except UIA_TRANSIENT_ERRORS:
            pass
        time.sleep(0.8)
        return True

    def _launch_commander_exe_fallback(self):
        """Start commander.exe directly (Mode B / Tools fallback)."""
        import subprocess

        exe = require_commander_exe()
        print("Launching commander.exe directly:", exe)
        subprocess.Popen([exe], close_fds=True)
        return self._wait_for_commander(timeout=90)

    def open_simplicity_commander(self, launch_from="auto", timeout=90):
        """
        Open Simplicity Commander.

        launch_from:
          - "exe": start commander.exe only (Mode B; no Studio/VS Code)
          - "vscode": Tools → Simplicity Commander (Mode A)
          - "auto": prefer VS Code Tools when VS Code is open, else exe
        """
        self.__init_commander_state()
        mode = str(launch_from or "auto").strip().lower()
        if mode not in {"auto", "exe", "vscode"}:
            mode = "auto"

        if self._get_commander_window() is not None:
            print("Simplicity Commander already open.")
            return self._get_commander_window()

        if mode == "exe":
            print("Opening Simplicity Commander via commander.exe (Mode B)...")
            return self._launch_commander_exe_fallback()

        vscode = None
        if hasattr(self, "_get_vscode_window"):
            vscode = self._get_vscode_window()

        if mode == "auto" and vscode is None:
            print(
                "VS Code not open; opening Simplicity Commander via "
                "commander.exe..."
            )
            return self._launch_commander_exe_fallback()

        return self.open_simplicity_commander_from_vscode(timeout=timeout)

    def open_simplicity_commander_from_vscode(self, timeout=90):
        """
        VS Code Si view: Tools → Simplicity Commander.

        Strategy:
        1) Find/click Simplicity Commander if already visible.
        2) Else expand Tools once, then find/click again.
        3) Else fallback to launching commander.exe.
        """
        self.__init_commander_state()
        print("Opening Simplicity Commander from VS Code Tools...")

        if self._get_commander_window() is not None:
            print("Simplicity Commander already open.")
            return self._get_commander_window()

        # Ensure Si view is open (Tools lives there).
        if hasattr(self, "ensure_silicon_labs_view_open"):
            self.ensure_silicon_labs_view_open(timeout=timeout)

        vscode = None
        if hasattr(self, "_get_vscode_window"):
            vscode = self._get_vscode_window()
        if vscode is None:
            print(
                "VS Code window not available for Tools launch; "
                "falling back to commander.exe."
            )
            return self._launch_commander_exe_fallback()

        window = vscode.wrapper_object()
        window.set_focus()
        time.sleep(0.4)

        start = time.time()
        expanded_once = False
        while time.time() - start < timeout:
            vscode = self._get_vscode_window()
            if vscode is None:
                time.sleep(0.5)
                continue
            window = vscode.wrapper_object()

            commander_item, commander_name = self._find_simplicity_commander_tool(
                window
            )
            if commander_item is not None:
                print("Launching from Tools:", repr(commander_name))
                try:
                    try:
                        commander_item.scroll_into_view()
                    except Exception:
                        pass
                    commander_item.click_input()
                except UIA_TRANSIENT_ERRORS as error:
                    print("Commander tool click warning:", error)
                    time.sleep(0.5)
                    continue

                try:
                    return self._wait_for_commander(timeout=60)
                except RuntimeError:
                    print(
                        "Commander window not detected after Tools click; "
                        "retrying..."
                    )
                    time.sleep(1.0)
                    continue

            if not expanded_once:
                expanded_once = True
                self._expand_tools_section_if_needed(window)
                time.sleep(0.5)
                continue

            print(
                "Simplicity Commander tool not visible yet; "
                "retrying Tools expand..."
            )
            # Second chance: click Tools header again only if still missing.
            tools, tools_name = self._find_tools_section_header(window)
            if tools is not None:
                print("Retry expand Tools:", repr(tools_name))
                try:
                    tools.click_input()
                except UIA_TRANSIENT_ERRORS:
                    pass
                time.sleep(1.0)
            else:
                time.sleep(1.0)

        print(
            "Could not open Simplicity Commander from Tools UI; "
            "using commander.exe fallback."
        )
        return self._launch_commander_exe_fallback()

    def _find_select_kit_tree_item(self, root):
        """
        From UIA dump: Select Kit is a TreeItem named exactly 'Select Kit...'.
        """
        ranked = []
        for element in root.descendants():
            try:
                name = element_name(element)
                if not name:
                    continue
                name_l = name.lower().strip()
                if name_l != "select kit..." and not name_l.startswith(
                    "select kit"
                ):
                    continue
                if element_type(element) != "TreeItem":
                    continue
                # Prefer exact 'Select Kit...'
                score = 0 if name_l == "select kit..." else 1
                ranked.append((score, element, name))
            except UIA_TRANSIENT_ERRORS:
                continue
        if not ranked:
            return None, None
        ranked.sort(key=lambda item: item[0])
        return ranked[0][1], ranked[0][2]

    def _find_kit_toolbar_combobox(self, root):
        """
        From UIA dump: empty-name ComboBox under ToolBar 'Connect'
        (top-left kit dropdown).
        """
        candidates = []
        for element in root.descendants():
            try:
                if element_type(element) != "ComboBox":
                    continue
                if not is_usable(element):
                    continue
                name = element_name(element).strip()
                # Kit dropdown has empty name; ignore 'Kit Information' combos.
                if name and "kit information" in name.lower():
                    continue
                rect = element.rectangle()
                # Top toolbar area (under menu bar).
                if rect.top > 120 or rect.height() < 10 or rect.width() < 40:
                    continue
                candidates.append((rect.left, rect.width(), element, name))
            except UIA_TRANSIENT_ERRORS:
                continue

        if not candidates:
            return None, None
        # Leftmost toolbar ComboBox is the kit selector.
        candidates.sort(key=lambda item: (item[0], -item[1]))
        element = candidates[0][2]
        name = candidates[0][3] or "<ComboBox empty name>"
        return element, name

    def _control_text_values(self, element):
        """Collect name / value / window_text strings for a UIA control."""
        values = []
        name = element_name(element)
        if name:
            values.append(name.strip())
        for attr in ("get_value", "window_text"):
            getter = getattr(element, attr, None)
            if getter is None:
                continue
            try:
                text = (getter() or "").strip()
            except Exception:
                continue
            if text:
                values.append(text)
        return values

    def _find_device_toolbar_control(self, root, expected_device=None):
        """
        Find the top-toolbar target-device Edit/ComboBox (shows Cortex-M4
        by default; must be set to SiWG917M111MGTBA for BRD2605A).
        """
        expected = str(expected_device or "").strip()
        expected_l = expected.lower()
        kit_combo, _ = self._find_kit_toolbar_combobox(root)
        kit_left = None
        if kit_combo is not None:
            try:
                kit_left = kit_combo.rectangle().left
            except UIA_TRANSIENT_ERRORS:
                kit_left = None

        ranked = []
        for element in root.descendants():
            try:
                ctype = element_type(element)
                if ctype not in {"Edit", "ComboBox"}:
                    continue
                if not is_usable(element):
                    continue
                rect = element.rectangle()
                # Same top toolbar band as the kit selector.
                if rect.top > 120 or rect.height() < 10 or rect.width() < 40:
                    continue
                name = element_name(element).strip()
                name_l = name.lower()
                if "kit information" in name_l:
                    continue
                if kit_left is not None and rect.left <= kit_left + 10:
                    # Skip the kit selector itself (leftmost toolbar combo).
                    continue

                values = self._control_text_values(element)
                values_l = " | ".join(values).lower()
                score = 5
                if "cortex-m4" in values_l or name_l == "cortex-m4":
                    score = 0
                elif expected_l and expected_l in values_l:
                    score = 1
                elif any(
                    token in values_l
                    for token in ("siwg917", "efr32", "efm32", "cortex", "mcu")
                ):
                    score = 2
                elif ctype == "Edit" and not name:
                    score = 3
                elif ctype == "ComboBox" and not name:
                    score = 4
                else:
                    continue

                # Prefer controls immediately right of the kit combo.
                distance = 0
                if kit_left is not None:
                    distance = max(0, rect.left - kit_left)
                ranked.append((score, distance, -rect.width(), element, name, values))
            except UIA_TRANSIENT_ERRORS:
                continue

        if not ranked:
            return None, None, []
        ranked.sort(key=lambda item: (item[0], item[1], item[2]))
        element = ranked[0][3]
        name = ranked[0][4] or "<device toolbar>"
        values = ranked[0][5]
        return element, name, values

    def _device_control_shows(self, element, device):
        """True when the toolbar device control already shows the target name."""
        wanted = str(device or "").strip().lower()
        if not wanted:
            return False
        for value in self._control_text_values(element):
            if wanted in value.lower():
                return True
        return False

    def set_commander_device_name(self, device, timeout=20):
        """
        Set Commander top-toolbar device name when it is not the default.

        Other boards keep Cortex-M4 (auto / default) and are skipped.
        SiWG917 (BRD2605A) needs SiWG917M111MGTBA because MINI debug mode
        cannot look up the target device automatically.
        """
        target = str(device or "").strip()
        if not target or target.lower() == "cortex-m4":
            print(
                "Commander device field: keeping default Cortex-M4 "
                f"(requested={target or 'Cortex-M4'!r})"
            )
            return True

        print(f"Setting Commander device name to: {target}")
        start = time.time()
        last_error = ""
        while time.time() - start < timeout:
            commander = self._get_commander_window()
            if commander is None:
                time.sleep(0.5)
                continue
            try:
                root = commander.wrapper_object()
            except UIA_TRANSIENT_ERRORS as error:
                last_error = str(error)
                time.sleep(0.5)
                continue

            control, control_name, values = self._find_device_toolbar_control(
                root, expected_device=target
            )
            if control is None:
                last_error = "device toolbar Edit/ComboBox not found"
                print("Device toolbar control not found yet...")
                time.sleep(0.6)
                continue

            if self._device_control_shows(control, target):
                print(
                    "Commander device already set:",
                    repr(target),
                    "| control:",
                    repr(control_name),
                    "| values:",
                    values,
                )
                return True

            print(
                "Device control:",
                repr(control_name),
                "| current:",
                values or ["<empty>"],
            )
            try:
                root.set_focus()
            except UIA_TRANSIENT_ERRORS:
                pass
            self._click_element(control)
            time.sleep(0.2)
            self._paste_text(target)
            time.sleep(0.2)
            send_keys("{ENTER}")
            time.sleep(0.6)

            root = self._get_commander_window().wrapper_object()
            control, control_name, values = self._find_device_toolbar_control(
                root, expected_device=target
            )
            if control is not None and self._device_control_shows(control, target):
                print(
                    "Commander device set to:",
                    repr(target),
                    "| control:",
                    repr(control_name),
                )
                return True

            last_error = (
                f"control={control_name!r} still shows {values!r}"
            )
            print("Device name not applied yet; retrying...", last_error)
            time.sleep(0.6)

        raise RuntimeError(
            "Could not set Commander toolbar device name to "
            f"{target!r}. Last error: {last_error}"
        )

    def _paste_text(self, text):
        """Paste text via clipboard; fall back to send_keys."""
        send_keys("^a{BACKSPACE}")
        try:
            import win32clipboard

            win32clipboard.OpenClipboard()
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(str(text))
            win32clipboard.CloseClipboard()
            send_keys("^v")
            return
        except Exception:
            send_keys(str(text), with_spaces=True)

    def _click_element(self, element):
        """Click a UIA element; fall back to center-point mouse click."""
        try:
            element.click_input()
            return
        except UIA_TRANSIENT_ERRORS:
            pass
        rect = element.rectangle()
        from pywinauto.mouse import click

        click(
            coords=(
                int((rect.left + rect.right) / 2),
                int((rect.top + rect.bottom) / 2),
            )
        )

    def _same_horizontal_band(self, rect_a, rect_b, slack=30):
        """True when two rects share roughly the same vertical band."""
        mid_a = (rect_a.top + rect_a.bottom) / 2
        mid_b = (rect_b.top + rect_b.bottom) / 2
        tolerance = max(slack, rect_a.height(), rect_b.height(), 30)
        return abs(mid_a - mid_b) <= tolerance

    def _iter_search_roots(self):
        """
        Yield UIA roots to search: Commander window + any popup/dropdown
        windows that may host the Enter IP Address footer.
        """
        roots = []
        commander = self._get_commander_window()
        if commander is not None:
            try:
                roots.append(commander.wrapper_object())
            except UIA_TRANSIENT_ERRORS:
                roots.append(commander)

        desktop = Desktop(backend="uia")
        for window in desktop.windows():
            try:
                if not window.is_visible():
                    continue
                title = (window.window_text() or "").strip()
                title_l = title.lower()
                # Skip VS Code / Studio / already-added Commander main window.
                if self._is_commander_title(title):
                    continue
                if "visual studio code" in title_l or title_l.endswith(" - code"):
                    continue
                if "simplicity studio" in title_l:
                    continue
                # Dropdown/popup often has empty or short title.
                rect = window.rectangle()
                if rect.width() < 80 or rect.height() < 40:
                    continue
                roots.append(
                    window.wrapper_object()
                    if hasattr(window, "wrapper_object")
                    else window
                )
            except UIA_TRANSIENT_ERRORS:
                continue
        return roots

    def _find_enter_ip_label(self, roots=None):
        """
        Find ONLY 'Enter IP Address:' (dropdown footer).

        Never match main-page Network Information 'IP Address:'.
        Searches Commander + popup windows. Position is not fixed.
        """
        if roots is None:
            roots = self._iter_search_roots()

        ranked = []
        for root in roots:
            try:
                descendants = root.descendants()
            except UIA_TRANSIENT_ERRORS:
                continue
            for element in descendants:
                try:
                    name = element_name(element)
                    if not name:
                        continue
                    name_l = name.lower().strip()
                    # Strict: must include 'enter ip address'
                    if "enter ip address" not in name_l:
                        continue
                    if not is_usable(element):
                        continue
                    ranked.append((0, element, name, root))
                except UIA_TRANSIENT_ERRORS:
                    continue

        if not ranked:
            return None, None, None
        ranked.sort(key=lambda item: item[0])
        return ranked[0][1], ranked[0][2], ranked[0][3]

    # Column-header / wrong Edit names that must NEVER be treated as IP field.
    _IP_EDIT_NAME_BLOCKLIST = frozenset(
        {
            "name",
            "nickname",
            "serial number",
            "serial",
            "ip address",
            "ip address:",
            "type",
            "favorite",
            "kit information",
            "log window",
            "search",
        }
    )

    def _find_ip_edit_relative_to_label(self, root, label):
        """
        Find the footer IP Edit immediately right of 'Enter IP Address:'.

        Rejects column-header Edits (e.g. name='Name') that previously stole focus.
        """
        try:
            label_rect = label.rectangle()
        except UIA_TRANSIENT_ERRORS:
            return None, None

        roots = [root] if root is not None else []
        for extra in self._iter_search_roots():
            if extra not in roots:
                roots.append(extra)

        ranked = []
        for search_root in roots:
            try:
                descendants = search_root.descendants()
            except UIA_TRANSIENT_ERRORS:
                continue
            for element in descendants:
                try:
                    ctype = element_type(element)
                    if ctype not in {"Edit", "Document"}:
                        continue
                    name = element_name(element)
                    name_l = (name or "").lower().strip()
                    if name_l in self._IP_EDIT_NAME_BLOCKLIST:
                        continue
                    if any(tok in name_l for tok in ("kit information", "log")):
                        continue

                    rect = element.rectangle()
                    if rect.width() <= 0 or rect.height() <= 0:
                        continue
                    # Footer IP box is small; reject tall/wide panes and headers.
                    if rect.height() > 40 or rect.width() > 350:
                        continue
                    if rect.height() < 12 or rect.width() < 40:
                        continue

                    # Must sit immediately to the right of the label.
                    if rect.left < label_rect.right - 5:
                        continue
                    if rect.left > label_rect.right + 120:
                        continue
                    if not self._same_horizontal_band(
                        label_rect, rect, slack=20
                    ):
                        continue

                    dist = abs(rect.left - label_rect.right) + abs(
                        ((rect.top + rect.bottom) / 2)
                        - ((label_rect.top + label_rect.bottom) / 2)
                    )
                    # Prefer unnamed / empty-name edits next to the label.
                    name_penalty = 0 if not name_l else 2
                    ranked.append(
                        (name_penalty, dist, rect.width(), element, name)
                    )
                except UIA_TRANSIENT_ERRORS:
                    continue

        if not ranked:
            return None, None
        ranked.sort(key=lambda item: (item[0], item[1], item[2]))
        return ranked[0][3], ranked[0][4]

    def _find_connect_relative_to_label(self, root, label, ip_edit=None):
        """
        Find Connect (Button/Text/Hyperlink) on the same footer row as
        'Enter IP Address:'. Searches all popup roots.
        """
        try:
            label_rect = label.rectangle()
        except UIA_TRANSIENT_ERRORS:
            return None, None

        edit_rect = None
        if ip_edit is not None:
            try:
                edit_rect = ip_edit.rectangle()
            except UIA_TRANSIENT_ERRORS:
                edit_rect = None

        roots = [root] if root is not None else []
        for extra in self._iter_search_roots():
            if extra not in roots:
                roots.append(extra)

        ranked = []
        for search_root in roots:
            try:
                descendants = search_root.descendants()
            except UIA_TRANSIENT_ERRORS:
                continue
            for element in descendants:
                try:
                    ctype = element_type(element)
                    if ctype not in {"Button", "Hyperlink", "Text"}:
                        continue
                    name = element_name(element)
                    name_l = (name or "").lower().strip()
                    if name_l != "connect":
                        continue
                    rect = element.rectangle()
                    if rect.width() < 8 or rect.height() < 8:
                        continue
                    if rect.width() > 220 or rect.height() > 50:
                        continue
                    if not self._same_horizontal_band(
                        label_rect, rect, slack=30
                    ):
                        continue
                    # Connect sits to the right of the label / IP edit.
                    anchor_right = (
                        edit_rect.right
                        if edit_rect is not None
                        else label_rect.right
                    )
                    if rect.left < anchor_right - 30:
                        continue

                    dist = abs(rect.left - anchor_right)
                    type_penalty = 0 if ctype == "Button" else 1
                    ranked.append(
                        (type_penalty, dist, element, name, ctype)
                    )
                except UIA_TRANSIENT_ERRORS:
                    continue

        if not ranked:
            return None, None
        ranked.sort(key=lambda item: (item[0], item[1]))
        best = ranked[0]
        return best[2], f"{best[3]} ({best[4]})"

    def _click_right_of_label_and_type(self, label, text):
        """
        Click the blank IP edit immediately right of 'Enter IP Address:'
        and paste the IP. Used when UIA Edit is missing or untrusted.
        """
        from pywinauto.mouse import click

        rect = label.rectangle()
        # Screenshot: white edit box starts ~40px right of the label text.
        x = int(rect.right + 50)
        y = int((rect.top + rect.bottom) / 2)
        print(f"Clicking footer IP field at ({x}, {y}) and pasting IP...")
        click(coords=(x, y))
        time.sleep(0.3)
        self._paste_text(text)
        time.sleep(0.4)
        return x, y

    def _click_footer_connect_by_geometry(self, label):
        """
        Click the footer Connect button by geometry relative to the label.

        Layout (screenshot): [Enter IP Address:] [IP edit ~140px] [Connect]
        """
        from pywinauto.mouse import click

        rect = label.rectangle()
        # IP field ~ label.right+50 .. +190; Connect center ~ label.right+230
        x = int(rect.right + 230)
        y = int((rect.top + rect.bottom) / 2)
        print(f"Clicking footer Connect by geometry at ({x}, {y})...")
        click(coords=(x, y))
        time.sleep(0.4)
        return True

    def _activate_footer_connect(self, label, root=None, ip_edit=None):
        """
        Activate footer Connect after IP is in the edit field.

        1) UIA Button/Text/Hyperlink named Connect on the footer row
        2) Geometry click to the right of the IP field (same Y as label)
        3) Last resort: Tab→Space/Enter from IP field
        """
        connect_btn, connect_name = self._find_connect_relative_to_label(
            root, label, ip_edit=ip_edit
        )
        if connect_btn is None:
            connect_btn, connect_name = self._find_any_footer_connect_button(
                label=label
            )

        if connect_btn is not None:
            print("Clicking footer Connect:", repr(connect_name))
            self._click_element(connect_btn)
            return True

        print("Connect UIA node missing; using footer geometry click...")
        self._click_footer_connect_by_geometry(label)

        # Also send Enter in case geometry hit the edit still focused.
        send_keys("{ENTER}")
        time.sleep(0.2)
        return True

    def _find_any_footer_connect_button(self, label=None):
        """
        Find Connect (Button/Text/Hyperlink) near the Enter IP footer.

        Searches Commander + popup roots. Prefers same vertical band as label.
        """
        label_rect = None
        if label is not None:
            try:
                label_rect = label.rectangle()
            except UIA_TRANSIENT_ERRORS:
                label_rect = None

        ranked = []
        for root in self._iter_search_roots():
            try:
                descendants = root.descendants()
            except UIA_TRANSIENT_ERRORS:
                continue
            for element in descendants:
                try:
                    ctype = element_type(element)
                    if ctype not in {"Button", "Text", "Hyperlink"}:
                        continue
                    name = element_name(element)
                    if (name or "").strip().lower() != "connect":
                        continue
                    rect = element.rectangle()
                    if rect.width() < 8 or rect.height() < 8:
                        continue
                    if rect.width() > 220 or rect.height() > 50:
                        continue

                    score = 5
                    if label_rect is not None:
                        if self._same_horizontal_band(
                            label_rect, rect, slack=35
                        ):
                            score = 0
                        if rect.left >= label_rect.right - 5:
                            score -= 1
                        dist = abs(
                            ((rect.top + rect.bottom) / 2)
                            - ((label_rect.top + label_rect.bottom) / 2)
                        )
                    else:
                        dist = rect.top
                    type_penalty = 0 if ctype == "Button" else 1
                    ranked.append((score + type_penalty, dist, element, name))
                except UIA_TRANSIENT_ERRORS:
                    continue

        if not ranked:
            return None, None
        ranked.sort(key=lambda item: (item[0], item[1]))
        return ranked[0][2], ranked[0][3]

    def _find_kit_row_by_ip(self, adapter_ip):
        """
        Find a kit list row in the open Select Kit dropdown that already
        shows the adapter IP (e.g. '440091518  10.208.71.60  IP').
        """
        ip = str(adapter_ip).strip()
        if not ip:
            return None, None

        ranked = []
        for root in self._iter_search_roots():
            try:
                descendants = root.descendants()
            except UIA_TRANSIENT_ERRORS:
                continue
            for element in descendants:
                try:
                    ctype = element_type(element)
                    if ctype not in {
                        "DataItem",
                        "ListItem",
                        "TreeItem",
                        "Text",
                        "Custom",
                    }:
                        continue
                    name = element_name(element) or ""
                    if ip not in name:
                        continue
                    # Skip the footer label itself / network info panes.
                    name_l = name.lower()
                    if "enter ip address" in name_l:
                        continue
                    if "not connected" in name_l:
                        continue
                    if not is_usable(element):
                        continue
                    rect = element.rectangle()
                    if rect.width() < 40 or rect.height() < 10:
                        continue
                    # Prefer fuller row names that also look like kit rows.
                    score = 0
                    if ctype in {"DataItem", "ListItem", "TreeItem"}:
                        score -= 2
                    if "ip" in name_l:
                        score -= 1
                    ranked.append((score, -len(name), element, name))
                except UIA_TRANSIENT_ERRORS:
                    continue

        if not ranked:
            return None, None
        ranked.sort(key=lambda item: (item[0], item[1]))
        return ranked[0][2], ranked[0][3]

    def _find_kit_row_by_serial(self, serialno, usb_only=True):
        """
        Find Select Kit row for a USB serial number.

        USB kits appear automatically (Type=USB). IP kits also show serials,
        so prefer rows that look like USB and reject IP-address rows.
        """
        serial = str(serialno or "").strip()
        if not serial:
            return None, None

        ranked = []
        for root in self._iter_search_roots():
            try:
                descendants = root.descendants()
            except UIA_TRANSIENT_ERRORS:
                continue
            for element in descendants:
                try:
                    ctype = element_type(element)
                    if ctype not in {
                        "DataItem",
                        "ListItem",
                        "TreeItem",
                        "Text",
                        "Custom",
                    }:
                        continue
                    name = element_name(element) or ""
                    if serial not in name:
                        continue
                    name_l = name.lower()
                    if "enter ip address" in name_l:
                        continue
                    if "not connected" in name_l:
                        continue
                    if not is_usable(element):
                        continue
                    rect = element.rectangle()
                    if rect.width() < 40 or rect.height() < 10:
                        continue

                    has_ip = bool(_IPV4_RE.search(name))
                    has_usb = "usb" in name_l
                    if usb_only and has_ip and not has_usb:
                        # IP kit row that happens to share/show a serial.
                        continue

                    score = 5
                    if has_usb:
                        score = 0
                    elif not has_ip:
                        score = 2
                    if ctype in {"DataItem", "ListItem", "TreeItem"}:
                        score -= 1
                    ranked.append((score, -len(name), element, name))
                except UIA_TRANSIENT_ERRORS:
                    continue

        if not ranked:
            return None, None
        ranked.sort(key=lambda item: (item[0], item[1]))
        return ranked[0][2], ranked[0][3]

    def _open_kit_dropdown(self, root):
        """
        Open the kit ComboBox dropdown (lists USB + IP kits).

        Do NOT click TreeItem 'Select Kit...' as the primary action.
        """
        combo, combo_name = self._find_kit_toolbar_combobox(root)
        if combo is None:
            item, name = self._find_select_kit_tree_item(root)
            if item is None:
                return False
            print("Opening dropdown via Select Kit TreeItem:", repr(name))
            self._click_element(item)
            time.sleep(0.8)
            return True

        print("Opening kit ComboBox dropdown:", repr(combo_name))
        self._click_element(combo)
        time.sleep(1.0)
        return True

    def _open_kit_dropdown_for_ip(self, root):
        """Backward-compatible alias for opening the kit dropdown."""
        return self._open_kit_dropdown(root)

    def _ensure_kit_dropdown_open(self, timeout=25):
        """Open Select Kit dropdown (USB or IP rows). Returns commander root."""
        start = time.time()
        opened_once = False
        while time.time() - start < timeout:
            commander = self._get_commander_window()
            if commander is None:
                time.sleep(0.5)
                continue
            root = commander.wrapper_object()

            # Dropdown is open if Enter IP footer OR any kit row is visible.
            label, label_name, label_root = self._find_enter_ip_label()
            if label is not None:
                print("Kit dropdown open (IP footer):", repr(label_name))
                return label_root or root

            if opened_once:
                # After open attempt, accept any searchable roots with rows.
                return root

            opened_once = True
            if not self._open_kit_dropdown(root):
                print("Kit ComboBox not found yet...")
            time.sleep(1.0)

        raise RuntimeError(
            "Could not open Simplicity Commander Select Kit dropdown."
        )

    def _ensure_enter_ip_ui(self, timeout=25):
        """
        Ensure kit dropdown is open and 'Enter IP Address:' label is visible.

        Returns (root, label_element, label_name).
        """
        start = time.time()
        opened_once = False
        while time.time() - start < timeout:
            commander = self._get_commander_window()
            if commander is None:
                time.sleep(0.5)
                continue
            root = commander.wrapper_object()

            label, label_name, label_root = self._find_enter_ip_label()
            if label is not None:
                print("Found IP footer label:", repr(label_name))
                return label_root or root, label, label_name

            if not opened_once:
                opened_once = True
                if not self._open_kit_dropdown(root):
                    print("Kit ComboBox not found yet...")
                time.sleep(1.0)
                continue

            print("Enter IP Address label not visible; reopening kit dropdown...")
            self._open_kit_dropdown(root)
            time.sleep(1.0)

        raise RuntimeError(
            "Could not find 'Enter IP Address:' in the open kit dropdown. "
            "Open Select Kit ComboBox and confirm the footer is visible."
        )

    def connect_kit_by_ip(self, adapter_ip, timeout=60):
        """
        Full kit connect flow (position-independent):

        1) Maximize Commander / open Select Kit dropdown
        2) Prefer clicking an existing kit row that already shows the IP
        3) Else use footer: Enter IP Address → paste IP → Connect
           (geometry-anchored; never trust Edit named 'Name')
        4) Wait until connected
        """
        ip = str(adapter_ip).strip()
        print(f"Connecting Simplicity Commander to adapter IP: {ip}")

        commander = self._get_commander_window() or self._wait_for_commander()
        self._maximize_commander()
        commander = self._get_commander_window() or commander
        try:
            commander.wrapper_object().set_focus()
        except UIA_TRANSIENT_ERRORS:
            pass
        time.sleep(0.4)

        root, label, label_name = self._ensure_enter_ip_ui(timeout=25)
        print("Using IP footer anchor:", repr(label_name))

        # --- Preferred: kit already listed with this IP ---
        kit_row, kit_name = self._find_kit_row_by_ip(ip)
        if kit_row is not None:
            print("Selecting existing kit row for IP:", repr(kit_name))
            self._click_element(kit_row)
            print("Waiting for kit connection before Flash/VCOM...")
            time.sleep(1.0)
            return self._wait_until_commander_connected(
                adapter_ip=ip,
                timeout=timeout,
            )

        print(
            "No existing kit row for",
            repr(ip),
            "; using Enter IP Address footer...",
        )

        # --- Footer IP: only trust a strict nearby Edit; else geometry ---
        ip_box, ip_name = self._find_ip_edit_relative_to_label(root, label)
        if ip_box is not None:
            print("Entering IP into footer Edit:", repr(ip_name or "<Edit>"))
            self._click_element(ip_box)
            time.sleep(0.25)
            self._paste_text(ip)
            time.sleep(0.4)
        else:
            print(
                "Trusted footer IP Edit not found; "
                "clicking blank field right of label..."
            )
            self._click_right_of_label_and_type(label, ip)

        # --- Footer Connect: UIA near label, else geometry click ---
        self._activate_footer_connect(label, root=root, ip_edit=ip_box)

        print("Waiting for kit connection before Flash/VCOM...")
        time.sleep(1.0)
        return self._wait_until_commander_connected(
            adapter_ip=ip,
            timeout=timeout,
        )

    def connect_kit_by_serial(self, serialno, timeout=60):
        """
        Select a USB kit by serial number from the Select Kit dropdown.

        USB kits appear automatically (Type=USB). Never uses Enter IP Address.
        """
        serial = str(serialno or "").strip()
        if not serial:
            raise ValueError("connect_kit_by_serial requires serialno")

        print(f"Connecting Simplicity Commander to USB serialno: {serial}")

        commander = self._get_commander_window() or self._wait_for_commander()
        self._maximize_commander()
        commander = self._get_commander_window() or commander
        try:
            commander.wrapper_object().set_focus()
        except UIA_TRANSIENT_ERRORS:
            pass
        time.sleep(0.4)

        start = time.time()
        last_error = ""
        while time.time() - start < min(timeout, 40):
            self._ensure_kit_dropdown_open(timeout=15)
            kit_row, kit_name = self._find_kit_row_by_serial(
                serial, usb_only=True
            )
            if kit_row is None:
                # Retry without USB-only filter if row name omits "USB".
                kit_row, kit_name = self._find_kit_row_by_serial(
                    serial, usb_only=False
                )
                if kit_row is not None:
                    name_l = (kit_name or "").lower()
                    if _IPV4_RE.search(kit_name or "") and "usb" not in name_l:
                        last_error = (
                            f"found IP row for serial {serial}: {kit_name!r}"
                        )
                        kit_row = None

            if kit_row is not None:
                print("Selecting USB kit row:", repr(kit_name))
                self._click_element(kit_row)
                print("Waiting for USB kit connection before Flash/VCOM...")
                time.sleep(1.0)
                return self._wait_until_commander_connected(
                    serialno=serial,
                    timeout=timeout,
                )

            last_error = f"USB serial row not found yet for {serial}"
            print(last_error, "; reopening Select Kit...")
            commander = self._get_commander_window()
            if commander is not None:
                self._open_kit_dropdown(commander.wrapper_object())
            time.sleep(1.0)

        raise RuntimeError(
            "Could not select USB kit in Simplicity Commander Select Kit "
            f"dropdown for serialno={serial!r}. {last_error}. "
            "Confirm the USB adapter is listed with Type=USB."
        )

    def connect_kit(self, connection, timeout=60):
        """Connect using resolved kit connection dict (ip or usb)."""
        connection = connection or {}
        if connection.get("use_ip", True):
            return self.connect_kit_by_ip(
                connection.get("adapter_ip"),
                timeout=timeout,
            )
        return self.connect_kit_by_serial(
            connection.get("serialno"),
            timeout=timeout,
        )

    def _control_is_enabled(self, element):
        """Best-effort enabled check for Browse/Flash buttons."""
        try:
            if hasattr(element, "is_enabled") and callable(element.is_enabled):
                return bool(element.is_enabled())
        except UIA_TRANSIENT_ERRORS:
            pass
        try:
            info = getattr(element, "element_info", None)
            if info is not None and hasattr(info, "enabled"):
                return bool(info.enabled)
        except UIA_TRANSIENT_ERRORS:
            pass
        return True

    def _kit_is_really_connected(self, root, adapter_ip=None, serialno=None):
        """
        Strong connection checks only.

        Do NOT treat bare IP text as connected (false positive while typing).
        """
        ip = str(adapter_ip or "").strip()
        serial = str(serialno or "").strip()
        text = self._collect_commander_text(root)
        text_l = text.lower()

        if "connected to" in text_l:
            return True, "log contains 'Connected to'"

        # Kit Information still saying Not Connected => not ready.
        # Require at least one positive signal below.
        positive = []
        still_not_connected = False

        for element in root.descendants():
            try:
                name = element_name(element)
                if not name:
                    continue
                name_l = name.lower().strip()
                ctype = element_type(element)

                if "connected to" in name_l:
                    return True, repr(name)

                if name_l == "not connected":
                    still_not_connected = True
                    continue

                # After connect, kit ComboBox often shows serial/IP in its name.
                if ctype == "ComboBox":
                    if ip and ip in name:
                        positive.append(f"toolbar ComboBox shows {ip}")
                    elif serial and serial in name:
                        positive.append(f"toolbar ComboBox shows {serial}")
            except UIA_TRANSIENT_ERRORS:
                continue

        if positive and not still_not_connected:
            return True, positive[0]

        # Connected log variants
        if "connection successful" in text_l or "device connected" in text_l:
            return True, "log connection success phrase"

        return False, ""

    def _wait_until_commander_connected(
        self, adapter_ip=None, serialno=None, timeout=90
    ):
        """Block until Commander is really connected (Flash becomes usable)."""
        ip = str(adapter_ip or "").strip()
        serial = str(serialno or "").strip()
        target = ip or serial or "(unknown)"
        start = time.time()
        last_reason = ""
        while time.time() - start < timeout:
            commander = self._get_commander_window()
            if commander is None:
                time.sleep(1)
                continue
            root = commander.wrapper_object()
            ok, reason = self._kit_is_really_connected(
                root, adapter_ip=ip, serialno=serial
            )
            if ok:
                print("Kit connected:", reason)
                # Give Flash page controls a moment to enable.
                time.sleep(1.5)
                return True
            last_reason = reason or "not connected yet"
            print("Waiting for connection...", last_reason)
            time.sleep(1.0)

        raise RuntimeError(
            f"Timed out waiting for Commander to connect to {target}. "
            "Flash stays disabled until the kit is connected."
        )

    def _click_left_nav(self, label):
        commander = self._get_commander_window()
        root = commander.wrapper_object()
        item, name = self._find_named_control(
            root,
            (label.lower(),),
            control_types=("Button", "TabItem", "ListItem", "TreeItem", "Text"),
        )
        if item is None:
            raise RuntimeError(f"Could not find Commander left-nav '{label}'")
        print("Opening Commander page:", repr(name))
        item.click_input()
        time.sleep(0.8)
        return True

    def _collect_commander_text(self, root):
        chunks = []
        seen = set()
        for element in root.descendants():
            try:
                name = element_name(element)
                if name and name not in seen:
                    seen.add(name)
                    chunks.append(name)
                for attr in ("get_value", "window_text"):
                    getter = getattr(element, attr, None)
                    if getter is None:
                        continue
                    try:
                        extra = (getter() or "").strip()
                    except Exception:
                        continue
                    if extra and extra not in seen:
                        seen.add(extra)
                        chunks.append(extra)
            except UIA_TRANSIENT_ERRORS:
                continue
        return "\n".join(chunks)

    def _handle_file_open_dialog(self, binary_path, timeout=30):
        """Select exact .s37 via full path in the Windows Open dialog."""
        path = str(Path(binary_path).resolve())
        if not Path(path).is_file():
            raise RuntimeError(f"Binary file does not exist for Browse: {path}")
        print("Selecting binary in file dialog:", path)

        desktop = Desktop(backend="uia")
        start = time.time()
        dialog = None
        while time.time() - start < timeout:
            for window in desktop.windows():
                try:
                    if not window.is_visible():
                        continue
                    title = (window.window_text() or "").strip().lower()
                    if any(
                        token in title
                        for token in ("open", "browse", "select file", "choose")
                    ):
                        dialog = window
                        break
                except UIA_TRANSIENT_ERRORS:
                    continue
            if dialog is not None:
                break
            time.sleep(0.4)

        if dialog is None:
            print("Open dialog not found; Alt+N then paste full path...")
            send_keys("%n")
            time.sleep(0.2)
            self._paste_text(path)
            time.sleep(0.2)
            send_keys("{ENTER}")
            time.sleep(1.0)
            return True

        print("Open dialog:", repr(dialog.window_text()))
        root = dialog.wrapper_object() if hasattr(dialog, "wrapper_object") else dialog
        try:
            root.set_focus()
        except UIA_TRANSIENT_ERRORS:
            pass
        time.sleep(0.2)

        edit = None
        ranked = []
        for element in root.descendants():
            try:
                if element_type(element) != "Edit":
                    continue
                name = element_name(element)
                name_l = name.lower().strip()
                rect = element.rectangle()
                if rect.width() < 50 or rect.height() < 10:
                    continue
                score = 5
                if "file name" in name_l or name_l in {"file name:", "filename"}:
                    score = 0
                elif "file" in name_l and "name" in name_l:
                    score = 1
                elif name_l == "":
                    score = 2
                else:
                    continue
                ranked.append((score, -rect.width(), element, name))
            except UIA_TRANSIENT_ERRORS:
                continue
        if ranked:
            ranked.sort(key=lambda item: (item[0], item[1]))
            edit = ranked[0][2]
            print("Filename Edit:", repr(ranked[0][3] or "<Edit>"))

        if edit is not None:
            self._click_element(edit)
        else:
            send_keys("%n")
        time.sleep(0.2)
        self._paste_text(path)
        time.sleep(0.3)

        open_btn = None
        for element in root.descendants():
            try:
                if element_type(element) != "Button":
                    continue
                if element_name(element).lower().strip() == "open":
                    open_btn = element
                    break
            except UIA_TRANSIENT_ERRORS:
                continue

        if open_btn is not None:
            print("Clicking Open in file dialog")
            self._click_element(open_btn)
        else:
            print("Open button not found; pressing Enter")
            send_keys("{ENTER}")

        wait_start = time.time()
        dialog_handle = getattr(dialog, "handle", None)
        while time.time() - wait_start < 15:
            still = False
            for window in desktop.windows():
                try:
                    if (
                        window.is_visible()
                        and dialog_handle is not None
                        and window.handle == dialog_handle
                    ):
                        still = True
                        break
                except UIA_TRANSIENT_ERRORS:
                    continue
            if not still:
                break
            time.sleep(0.3)
        time.sleep(0.5)
        return True

    def _flash_binary_field_has_file(self, root, binary_path):
        """True when Flash page shows the selected .s37 path/name."""
        wanted = Path(binary_path).name.lower()
        full = str(Path(binary_path)).lower().replace("/", "\\")
        for element in root.descendants():
            try:
                ctype = element_type(element)
                if ctype not in {"Edit", "Document", "ComboBox", "Text"}:
                    continue
                values = [element_name(element)]
                for attr in ("get_value", "window_text"):
                    getter = getattr(element, attr, None)
                    if getter is None:
                        continue
                    try:
                        values.append((getter() or "").strip())
                    except Exception:
                        pass
                for value in values:
                    text = (value or "").lower().replace("/", "\\")
                    if wanted in text or full in text:
                        return True, value
            except UIA_TRANSIENT_ERRORS:
                continue
        return False, ""

    def _find_binary_file_label(self, root):
        """Find the 'Binary File' label on the Flash page."""
        ranked = []
        for element in root.descendants():
            try:
                name = (element_name(element) or "").strip()
                name_l = name.lower()
                if "binary file" not in name_l:
                    continue
                if element_type(element) not in {"Text", "Label", "Edit"}:
                    # Still allow if name is exactly the label.
                    if name_l not in {"binary file", "binary file:"}:
                        continue
                if not is_usable(element):
                    continue
                rect = element.rectangle()
                if rect.width() < 20 or rect.height() < 8:
                    continue
                score = 0 if name_l in {"binary file", "binary file:"} else 1
                ranked.append((score, element, name))
            except UIA_TRANSIENT_ERRORS:
                continue
        if not ranked:
            return None, None
        ranked.sort(key=lambda item: item[0])
        return ranked[0][1], ranked[0][2]

    def _find_binary_file_edit(self, root):
        """
        Find the Binary File path Edit on the Flash page
        (wide edit left of Browse..., under Binary File label).
        """
        label, _ = self._find_binary_file_label(root)
        label_rect = None
        if label is not None:
            try:
                label_rect = label.rectangle()
            except UIA_TRANSIENT_ERRORS:
                label_rect = None

        browse, _, _ = self._find_flash_browse_button(root)
        browse_rect = None
        if browse is not None:
            try:
                browse_rect = browse.rectangle()
            except UIA_TRANSIENT_ERRORS:
                browse_rect = None

        ranked = []
        for element in root.descendants():
            try:
                ctype = element_type(element)
                if ctype not in {"Edit", "Document", "ComboBox"}:
                    continue
                name = element_name(element) or ""
                name_l = name.lower().strip()
                # Skip unrelated edits.
                if any(
                    tok in name_l
                    for tok in (
                        "flash start",
                        "start address",
                        "log window",
                        "kit information",
                        "serial",
                        "nickname",
                    )
                ):
                    continue
                rect = element.rectangle()
                # Binary File box is a wide single-line path field.
                if rect.width() < 120 or rect.height() < 12:
                    continue
                if rect.height() > 50 or rect.width() > 2000:
                    continue

                score = 5
                if "binary" in name_l and "file" in name_l:
                    score = 0
                elif name_l in {"", "binary file", "binary file:"}:
                    score = 1

                if label_rect is not None:
                    # Prefer edit to the right / same band as Binary File label.
                    if self._same_horizontal_band(label_rect, rect, slack=40):
                        score -= 2
                    if rect.left >= label_rect.left - 20:
                        score -= 1
                    # Prefer below or same row as label.
                    if rect.top < label_rect.top - 60:
                        score += 3

                if browse_rect is not None:
                    # Edit sits left of Browse on the same row.
                    if self._same_horizontal_band(browse_rect, rect, slack=25):
                        score -= 2
                    if rect.right <= browse_rect.left + 10:
                        score -= 1
                    else:
                        score += 2

                ranked.append((score, -rect.width(), element, name))
            except UIA_TRANSIENT_ERRORS:
                continue

        if not ranked:
            return None, None
        ranked.sort(key=lambda item: (item[0], item[1]))
        return ranked[0][2], ranked[0][3]

    def _paste_path_into_binary_file_field(self, root, binary_path):
        """
        Paste full .s37 path into Flash 'Binary File' input (no Browse dialog).
        """
        path = str(Path(binary_path).resolve())
        edit, edit_name = self._find_binary_file_edit(root)

        if edit is not None:
            print(
                "Pasting binary path into Binary File field:",
                repr(edit_name or "<Edit>"),
            )
            print("  path:", path)
            self._click_element(edit)
            time.sleep(0.2)
            self._paste_text(path)
            time.sleep(0.4)
            # Commit path (some Commander builds need Enter/Tab).
            send_keys("{TAB}")
            time.sleep(0.3)
            return True

        # Geometry fallback: click right of 'Binary File' label into the box.
        label, label_name = self._find_binary_file_label(root)
        if label is None:
            print("Binary File label/edit not found for path paste.")
            return False

        from pywinauto.mouse import click

        rect = label.rectangle()
        x = int(rect.right + 80)
        y = int((rect.top + rect.bottom) / 2)
        print(
            f"Binary File Edit UIA missing; clicking field at ({x}, {y}) "
            f"beside {label_name!r} and pasting path..."
        )
        print("  path:", path)
        click(coords=(x, y))
        time.sleep(0.25)
        self._paste_text(path)
        time.sleep(0.4)
        send_keys("{TAB}")
        time.sleep(0.3)
        return True

    def _find_flash_browse_button(self, root):
        """Find enabled Browse button on Flash page (readiness signal only)."""
        ranked = []
        for element in root.descendants():
            try:
                if element_type(element) != "Button":
                    continue
                name = element_name(element)
                name_l = name.lower().strip()
                if "browse" not in name_l:
                    continue
                if not is_usable(element):
                    continue
                enabled = self._control_is_enabled(element)
                score = 0 if enabled else 5
                ranked.append((score, element, name, enabled))
            except UIA_TRANSIENT_ERRORS:
                continue
        if not ranked:
            return None, None, False
        ranked.sort(key=lambda item: item[0])
        best = ranked[0]
        return best[1], best[2], best[3]

    def _find_flash_action_button(self, root):
        """Find the main enabled Flash action button on the Flash page."""
        flash_btn = None
        flash_name = ""
        for element in root.descendants():
            try:
                name = element_name(element)
                name_l = name.lower().strip()
                if element_type(element) != "Button":
                    continue
                if name_l == "flash" or name_l.startswith("flash "):
                    if "erase" in name_l or "protect" in name_l:
                        continue
                    if not self._control_is_enabled(element):
                        continue
                    flash_btn = element
                    flash_name = name
                    if name_l == "flash":
                        break
            except UIA_TRANSIENT_ERRORS:
                continue
        return flash_btn, flash_name

    def flash_binary(
        self, binary_path, timeout=180, adapter_ip=None, serialno=None
    ):
        """
        Flash page → paste full .s37 path into Binary File → Flash → wait.

        Does NOT use Browse / Open file dialog. Requires kit connected first
        (Binary File / Flash stay disabled until connected).
        """
        binary = Path(binary_path)
        if not binary.is_file():
            raise RuntimeError(f"Binary not found for flashing: {binary}")

        path = str(binary.resolve())
        print("Flashing binary via Commander GUI:", path)

        commander = self._get_commander_window()
        if commander is not None:
            root = commander.wrapper_object()
            ok, reason = self._kit_is_really_connected(
                root, adapter_ip=adapter_ip, serialno=serialno
            )
            if not ok:
                print(
                    "Kit not connected yet before Flash; waiting for connection..."
                )
                self._wait_until_commander_connected(
                    adapter_ip=adapter_ip,
                    serialno=serialno,
                    timeout=90,
                )

        self._click_left_nav("flash")
        time.sleep(0.8)

        # Wait until Flash page controls are enabled (kit ready).
        start = time.time()
        root = None
        while time.time() - start < 60:
            commander = self._get_commander_window()
            root = commander.wrapper_object()

            ok, _ = self._kit_is_really_connected(
                root, adapter_ip=adapter_ip, serialno=serialno
            )
            if not ok:
                print("Connection lost/not ready on Flash page; waiting...")
                self._wait_until_commander_connected(
                    adapter_ip=adapter_ip,
                    serialno=serialno,
                    timeout=60,
                )
                self._click_left_nav("flash")
                time.sleep(0.8)
                continue

            browse, browse_name, browse_enabled = self._find_flash_browse_button(
                root
            )
            edit, _ = self._find_binary_file_edit(root)
            flash_btn, _ = self._find_flash_action_button(root)
            if edit is not None or browse_enabled or flash_btn is not None:
                print(
                    "Flash page ready "
                    f"(binary_edit={'yes' if edit else 'no'}, "
                    f"browse_enabled={browse_enabled}, "
                    f"flash_btn={'yes' if flash_btn else 'no'})"
                )
                break
            if browse is not None and not browse_enabled:
                print(
                    "Flash controls still disabled (kit not ready). Waiting...",
                    repr(browse_name),
                )
            else:
                print("Flash Binary File controls not ready yet...")
            time.sleep(1.0)
        else:
            raise RuntimeError(
                "Flash page controls not ready. Ensure kit is connected first."
            )

        # Paste path into Binary File (no Browse dialog).
        selected_ok = False
        selected_value = ""
        for attempt in range(1, 4):
            root = self._get_commander_window().wrapper_object()
            print(f"Setting Binary File path (attempt {attempt}/3)...")
            if not self._paste_path_into_binary_file_field(root, path):
                time.sleep(0.5)
                continue

            root = self._get_commander_window().wrapper_object()
            selected_ok, selected_value = self._flash_binary_field_has_file(
                root, path
            )
            if selected_ok:
                print("Binary File field set to:", repr(selected_value))
                break
            print(
                "Binary File field does not show pasted .s37 yet; retrying..."
            )
            time.sleep(0.6)

        if not selected_ok:
            raise RuntimeError(
                "Could not paste Binary File path into Flash page: "
                f"{path}"
            )

        root = self._get_commander_window().wrapper_object()
        flash_btn, flash_name = self._find_flash_action_button(root)
        if flash_btn is None:
            # Re-find after a short wait — paste/Tab may re-enable Flash.
            time.sleep(0.8)
            root = self._get_commander_window().wrapper_object()
            flash_btn, flash_name = self._find_flash_action_button(root)

        if flash_btn is None:
            raise RuntimeError(
                "Could not find enabled Flash button on Flash page."
            )

        print("Clicking Flash button:", repr(flash_name))
        self._click_element(flash_btn)

        start = time.time()
        last_text = ""
        while time.time() - start < timeout:
            root = self._get_commander_window().wrapper_object()
            last_text = self._collect_commander_text(root)
            text_l = last_text.lower()

            if any(
                token in text_l
                for token in (
                    "flashing failed",
                    "failed to flash",
                    "error while flashing",
                    "could not open",
                )
            ):
                raise RuntimeError(
                    "Commander Flash reported failure.\n"
                    f"Log excerpt:\n{last_text[-2000:]}"
                )

            if any(
                token in text_l
                for token in (
                    "done!",
                    "flashing completed",
                    "upload done",
                    "successfully flashed",
                    "flashed successfully",
                    "verify successful",
                    "programming successful",
                )
            ):
                print("Flash completed successfully.")
                return True

            time.sleep(1.5)

        raise RuntimeError(
            "Timed out waiting for successful Flash status.\n"
            f"Last Commander text excerpt:\n{last_text[-2000:]}"
        )

    def connect_vcom(self, timeout=30):
        """Left nav → VCOM → Connect."""
        print("Opening VCOM and connecting...")
        self._click_left_nav("vcom")

        commander = self._get_commander_window()
        root = commander.wrapper_object()

        connect_btn, connect_name = self._find_named_control(
            root,
            ("connect",),
            control_types=("Button",),
        )
        if connect_btn is None:
            raise RuntimeError("Could not find VCOM Connect button.")

        print("Clicking VCOM Connect:", repr(connect_name))
        connect_btn.click_input()
        time.sleep(1.0)

        # Optional: wait until Connect becomes Disconnect.
        start = time.time()
        while time.time() - start < timeout:
            root = self._get_commander_window().wrapper_object()
            disconnect, _ = self._find_named_control(
                root,
                ("disconnect",),
                control_types=("Button",),
            )
            if disconnect is not None:
                print("VCOM connected.")
                return True
            # Some builds keep Connect label; accept console welcome text.
            text_l = self._collect_commander_text(root).lower()
            if "welcome to the vcom console" in text_l:
                return True
            time.sleep(0.5)

        print("VCOM Connect clicked (disconnect label not observed).")
        return True

    def reset_device_via_cli(
        self,
        device,
        adapter_ip=None,
        serialno=None,
        use_ip=None,
        settle_seconds=1.0,
    ):
        """
        Reset board using Commander CLI (no GUI reset control):

          IP:  commander device reset --ip <IP> --device <DEVICE>
          USB: commander device reset --serialno <SERIAL> --device <DEVICE>
        """
        exe = require_commander_exe()
        device_name = str(device or "Cortex-M4").strip()
        ip = str(adapter_ip or "").strip()
        serial = str(serialno or "").strip()

        if use_ip is None:
            use_ip = bool(ip) and not serial

        cmd = [exe, "device", "reset"]
        if use_ip:
            if not ip:
                raise ValueError("IP reset requires adapter_ip")
            cmd.extend(["--ip", ip])
        else:
            if not serial:
                raise ValueError("USB reset requires serialno")
            cmd.extend(["--serialno", serial])
        cmd.extend(["--device", device_name])

        print("Resetting device via CLI:", " ".join(cmd))
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(
                "Commander device reset failed.\n"
                f"exit={completed.returncode}\n"
                f"stdout={completed.stdout}\n"
                f"stderr={completed.stderr}"
            )
        print("Device reset OK. Waiting", settle_seconds, "s...")
        time.sleep(settle_seconds)
        return True

    def _looks_like_commander_status_log(self, text):
        """
        True for the bottom Commander Log pane (flash/connect status),
        not the VCOM Console serial output.
        """
        text_l = (text or "").lower()
        if not text_l:
            return False
        status_tokens = (
            "flashing completed successfully",
            "uploading flashloader",
            "waiting for flashloader",
            "rps header address",
            "attempting to connect to ip",
            "can not look up target device automatically",
            "writing data...",
            "waiting for bootloader",
        )
        hits = sum(1 for token in status_tokens if token in text_l)
        # Timestamped Commander log lines: "10:44:33.123 ..."
        stamp_hits = len(
            re.findall(r"\b\d{1,2}:\d{2}:\d{2}\.\d{3}\b", text or "")
        )
        return hits >= 2 or (hits >= 1 and stamp_hits >= 2) or stamp_hits >= 3

    def _looks_like_vcom_serial_text(self, text):
        """True when text looks like MCU UART / VCOM Console output."""
        text_l = (text or "").lower()
        if not text_l:
            return False
        if self._looks_like_commander_status_log(text):
            return False
        markers = (
            "welcome to the vcom console",
            "starting ml blink application",
            "model loaded successfully",
            "rest of the output will only print",
            "=== session start ===",
            "magic wand",
            "model profiler",
            "image classifier",
            "anomaly detection",
            "initializing",
            "loading model",
            "heard on",
            "heard off",
            "label=on",
            "label=off",
            "detected class=",
        )
        return any(marker in text_l for marker in markers)

    def _control_content_text(self, element):
        """Best-effort body text for a Document/Edit/Text control."""
        chunks = []
        name = element_name(element)
        if name:
            chunks.append(name.strip())
        for attr in ("get_value", "window_text"):
            getter = getattr(element, attr, None)
            if getter is None:
                continue
            try:
                extra = (getter() or "").strip()
            except Exception:
                continue
            if extra:
                chunks.append(extra)
        if not chunks:
            return ""
        # Prefer the longest non-empty representation of this control.
        chunks.sort(key=len, reverse=True)
        return chunks[0]

    def _find_vcom_console_label(self, root):
        """Locate the 'VCOM Console' heading on the VCOM page."""
        ranked = []
        for element in root.descendants():
            try:
                name = element_name(element).strip()
                if not name:
                    continue
                name_l = name.lower()
                if "vcom console" not in name_l:
                    continue
                if not is_usable(element):
                    continue
                score = 0 if name_l == "vcom console" else 1
                ranked.append((score, element, name))
            except UIA_TRANSIENT_ERRORS:
                continue
        if not ranked:
            return None, None
        ranked.sort(key=lambda item: item[0])
        return ranked[0][1], ranked[0][2]

    def _read_vcom_console_text(self):
        """
        Read serial text from the VCOM Console pane only.

        Do NOT use the bottom Commander Log (flash/connect status). Previous
        logic picked the longest window text and captured Log instead of UART.
        """
        commander = self._get_commander_window()
        root = commander.wrapper_object()
        label, _ = self._find_vcom_console_label(root)
        label_rect = None
        window_bottom = None
        try:
            window_bottom = root.rectangle().bottom
        except UIA_TRANSIENT_ERRORS:
            window_bottom = None
        if label is not None:
            try:
                label_rect = label.rectangle()
            except UIA_TRANSIENT_ERRORS:
                label_rect = None

        ranked = []
        for element in root.descendants():
            try:
                ctype = element_type(element).lower()
                if ctype not in {"document", "edit", "text"}:
                    continue
                if not is_usable(element):
                    continue
                rect = element.rectangle()
                if rect.width() < 80 or rect.height() < 40:
                    continue

                text = self._control_content_text(element)
                if not text or len(text) < 8:
                    continue
                # Never accept the bottom Commander status Log pane.
                if self._looks_like_commander_status_log(text):
                    continue

                score = 50
                text_l = text.lower()
                if "welcome to the vcom" in text_l:
                    score = 0
                elif self._looks_like_vcom_serial_text(text):
                    score = 1
                elif ctype in {"document", "edit"} and rect.height() >= 80:
                    score = 10
                else:
                    # Generic short Text labels are usually not the console.
                    if ctype == "text" and len(text) < 40:
                        continue
                    score = 30

                # Prefer controls under/near the VCOM Console heading.
                if label_rect is not None:
                    if rect.top + 5 < label_rect.top:
                        score += 20
                    elif abs(rect.top - label_rect.bottom) < 250:
                        score -= 5
                    # Same horizontal content column as the heading.
                    if rect.left + 40 < label_rect.left:
                        score += 8

                # Reject thin strips glued to the window bottom (Log).
                if window_bottom is not None and rect.bottom >= window_bottom - 15:
                    if rect.height() < 160:
                        continue
                    score += 15

                ranked.append((score, -len(text), -rect.height(), text))
            except UIA_TRANSIENT_ERRORS:
                continue

        if ranked:
            ranked.sort(key=lambda item: (item[0], item[1], item[2]))
            return ranked[0][3]

        # Last resort: scan all collected text but still drop status Log.
        fallback = self._collect_commander_text(root)
        if fallback and not self._looks_like_commander_status_log(fallback):
            return fallback
        # If only Log-like text exists, return empty so capture keeps waiting.
        return ""

    def _capture_vcom_text(self, seconds, expected=None):
        """
        Poll VCOM Console for ``seconds`` and return the best serial snapshot.
        Ignores bottom Commander status Log text.
        """
        expected = list(expected or [])
        seconds = int(seconds)
        start = time.time()
        combined = ""
        while time.time() - start < seconds:
            chunk = (self._read_vcom_console_text() or "").strip()
            if not chunk:
                time.sleep(1.0)
                continue
            if self._looks_like_commander_status_log(chunk):
                time.sleep(1.0)
                continue

            if not combined:
                combined = chunk
            elif self._looks_like_vcom_serial_text(chunk) and not (
                self._looks_like_vcom_serial_text(combined)
            ):
                combined = chunk
            elif len(chunk) >= len(combined):
                combined = chunk
            elif expected and all(item in combined for item in expected):
                break
            time.sleep(1.0)
        return combined

    def _save_and_validate_vcom(
        self,
        combined,
        application,
        expected,
        board=None,
        build_folder=None,
        project_dir=None,
        project_hint=None,
        waited_seconds=None,
    ):
        """Save VCOM log and assert all expected strings are present."""
        print("VCOM capture length:", len(combined))
        if combined:
            preview = combined.replace("\r", "\\r")[:240]
            print("VCOM capture preview:", repr(preview))

        log_path = None
        if board:
            # Mode B often omits build_folder; still archive under gcc/llvm.
            effective_build_folder = resolve_build_folder_for_archive(
                build_folder=build_folder,
                compiler=None,
            )
            if not str(build_folder or "").strip():
                print(
                    "VCOM save: build_folder missing; "
                    f"using {effective_build_folder!r}"
                )
            try:
                log_path = save_vcom_log(
                    text=combined,
                    board=board,
                    build_folder=effective_build_folder,
                    application=application,
                    project_dir=project_dir
                    or getattr(self, "_last_project_dir", None),
                    project_hint=project_hint,
                )
            except Exception as error:
                print("Warning: could not save VCOM log:", error)

        if not combined.strip():
            waited = waited_seconds if waited_seconds is not None else "?"
            raise RuntimeError(
                "VCOM capture is empty after reset "
                f"(waited {waited}s)."
                + (f"\nLog file: {log_path}" if log_path else "")
            )

        missing = [item for item in expected if item not in combined]
        if missing:
            preview = combined[-3000:]
            raise RuntimeError(
                "VCOM validation FAILED for "
                f"{application!r}. Missing string(s): {missing}\n"
                f"VCOM excerpt:\n{preview}"
                + (f"\nFull log: {log_path}" if log_path else "")
            )

        print("VCOM validation PASSED for", repr(application))
        if log_path is not None:
            print("VCOM log file:", log_path)
        return True

    def capture_and_validate_vcom(
        self,
        application,
        capture_seconds=None,
        board=None,
        build_folder=None,
        project_dir=None,
        project_hint=None,
    ):
        """
        Capture VCOM for capture_seconds after reset, save log under
        vcom_path/<board>/<toolchain>/<app>/vcom.log, then
        validate expected strings for the matrix application name.
        """
        expected = expected_logs_for_application(application)
        seconds = int(
            capture_seconds
            if capture_seconds is not None
            else VCOM_CAPTURE_SECONDS
        )
        print(
            f"Capturing VCOM for {seconds}s; expecting "
            f"{len(expected)} log string(s) for {application!r}"
        )
        combined = self._capture_vcom_text(seconds, expected=expected)
        return self._save_and_validate_vcom(
            combined=combined,
            application=application,
            expected=expected,
            board=board,
            build_folder=build_folder,
            project_dir=project_dir,
            project_hint=project_hint,
            waited_seconds=seconds,
        )

    def _audio_capture_windows(
        self,
        application,
        on_capture_seconds=None,
        off_capture_seconds=None,
    ):
        """Return (on_seconds, off_seconds) for audio VCOM capture windows."""
        on_seconds = int(
            on_capture_seconds
            if on_capture_seconds is not None
            else RASPI_AUDIO_ON_CAPTURE_SECONDS
        )
        if off_capture_seconds is not None:
            off_seconds = int(off_capture_seconds)
        elif application_uses_sequential_blink_audio(application):
            off_seconds = int(RASPI_AUDIO_SEQUENTIAL_OFF_CAPTURE_SECONDS)
        else:
            off_seconds = int(RASPI_AUDIO_OFF_CAPTURE_SECONDS)
        return on_seconds, off_seconds

    def _merge_vcom_captures(self, first, second):
        """Merge two VCOM snapshots (prefer fuller console; else concatenate)."""
        first = (first or "").strip()
        second = (second or "").strip()
        if not first:
            return second
        if not second:
            return first
        if second in first:
            return first
        if first in second:
            return second
        return f"{first}\n{second}"

    def capture_and_validate_vcom_with_audio(
        self,
        application,
        board=None,
        build_folder=None,
        project_dir=None,
        project_hint=None,
        on_capture_seconds=None,
        off_capture_seconds=None,
    ):
        """
        Audio apps over IP: Pi SSH ffplay on.m4a / off.m4a while VCOM connected.

        Sequence (no Commander/Studio media GUI):
          1) play on.m4a  → capture VCOM (~15s)
          2) play off.m4a → capture VCOM (~15s, or 20s sequential blink)
          3) stop ffplay
          4) validate expected strings from application_expected_logs.yaml

        USB mode must NOT call this — use human-spoken path instead.
        """
        expected = expected_logs_for_application(application)
        on_seconds, off_seconds = self._audio_capture_windows(
            application,
            on_capture_seconds=on_capture_seconds,
            off_capture_seconds=off_capture_seconds,
        )

        print(
            f"Audio VCOM validation (Raspberry Pi) for {application!r}: "
            f"on={on_seconds}s off={off_seconds}s; "
            f"expecting {len(expected)} string(s)"
        )

        combined = ""
        with RaspiAudioController() as audio:
            audio.ensure_audio_files(clips=("on", "off"))

            print("Playing on.m4a on Raspberry Pi...")
            audio.play("on")
            on_text = self._capture_vcom_text(on_seconds, expected=expected)
            if on_text:
                combined = on_text
                print("VCOM after on.m4a length:", len(on_text))

            print("Playing off.m4a on Raspberry Pi...")
            audio.play("off")
            off_text = self._capture_vcom_text(off_seconds, expected=expected)
            if off_text:
                combined = self._merge_vcom_captures(combined, off_text)
                print("VCOM after off.m4a length:", len(off_text))

            print("Stopping ffplay on Raspberry Pi...")
            audio.stop()

        return self._save_and_validate_vcom(
            combined=combined,
            application=application,
            expected=expected,
            board=board,
            build_folder=build_folder,
            project_dir=project_dir,
            project_hint=project_hint,
            waited_seconds=on_seconds + off_seconds,
        )

    def capture_and_validate_vcom_with_human_audio(
        self,
        application,
        board=None,
        build_folder=None,
        project_dir=None,
        project_hint=None,
        on_capture_seconds=None,
        off_capture_seconds=None,
    ):
        """
        Audio apps over USB: no Raspberry Pi.

        Human speaks "on" then "off" near the board mic while VCOM captures.
        Prints clear prompts; does not block on stdin (CI-safe timed windows).
        """
        expected = expected_logs_for_application(application)
        on_seconds, off_seconds = self._audio_capture_windows(
            application,
            on_capture_seconds=on_capture_seconds,
            off_capture_seconds=off_capture_seconds,
        )

        print("")
        print("=" * 70)
        print("USB AUDIO MODE — Raspberry Pi DISABLED")
        print(f"Application: {application}")
        print("Please speak near the board microphone when prompted.")
        print("=" * 70)
        print(
            f"Human audio VCOM validation for {application!r}: "
            f"on={on_seconds}s off={off_seconds}s; "
            f"expecting {len(expected)} string(s)"
        )

        print("")
        print(">>> SPEAK NOW: say 'ON' (or the wake/on phrase)")
        print(f">>> Capturing VCOM for {on_seconds}s...")
        on_text = self._capture_vcom_text(on_seconds, expected=expected)
        combined = on_text or ""
        if on_text:
            print("VCOM after human ON length:", len(on_text))

        print("")
        print(">>> SPEAK NOW: say 'OFF' (or the off phrase)")
        print(f">>> Capturing VCOM for {off_seconds}s...")
        off_text = self._capture_vcom_text(off_seconds, expected=expected)
        if off_text:
            combined = self._merge_vcom_captures(combined, off_text)
            print("VCOM after human OFF length:", len(off_text))

        return self._save_and_validate_vcom(
            combined=combined,
            application=application,
            expected=expected,
            board=board,
            build_folder=build_folder,
            project_dir=project_dir,
            project_hint=project_hint,
            waited_seconds=on_seconds + off_seconds,
        )

    def run_commander_flash_and_vcom_test(
        self,
        binary_path,
        application,
        adapter_ip=None,
        commander_options=None,
        capture_seconds=None,
        board=None,
        build_folder=None,
        project_hint=None,
        use_ip=None,
        serialno=None,
        launch_commander_from="auto",
    ):
        """
        Full post-build hardware validation:

        open Commander → Select Kit (IP or USB serial) → set device →
        Flash → VCOM → CLI reset (same IP/serial) →
        audio apps:
          - use_ip true  → Raspberry Pi on/off ffplay + dual capture
          - use_ip false → human speaks on/off (no Pi) + dual capture
        → validate + save logs.

        GUI scope: Select Kit, Flash, VCOM Connect, Reset, read VCOM text.
        Audio (IP): Raspberry Pi SSH + ffplay only (never GUI media).
        Audio (USB): human voice only — never Raspberry Pi.

        launch_commander_from: "auto" | "vscode" | "exe"
          Mode B should pass "exe" so Studio/VS Code are never required.
        """
        connection = resolve_kit_connection(
            use_ip=use_ip,
            adapter_ip=adapter_ip,
            commander_options=commander_options,
            serialno=serialno,
            board=board,
            auto_detect_usb=True,
        )
        device = connection["device"]
        ip = connection.get("adapter_ip")
        serial = connection.get("serialno")
        ip_mode = bool(connection.get("use_ip", True))
        needs_audio = application_requires_audio(application)

        print("")
        print("=" * 70)
        print("COMMANDER GUI + VCOM VALIDATION")
        print(f"Kit mode: {'IP' if ip_mode else 'USB'}")
        if ip_mode:
            print(f"IP: {ip}")
        else:
            print(f"Serialno: {serial}")
        print(f"Device: {device}")
        print(f"Binary: {binary_path}")
        print(f"Application: {application}")
        print(f"Commander launch: {launch_commander_from}")
        print(f"Requires audio: {needs_audio}")
        if needs_audio:
            print(
                "Audio source:",
                "Raspberry Pi ffplay" if ip_mode else "Human (USB — no Pi)",
            )
        print("=" * 70)

        self.open_simplicity_commander(launch_from=launch_commander_from)
        self._maximize_commander()
        # 1) Select Kit  2) device name  3) Flash  4) VCOM  5) Reset
        self.connect_kit(connection)
        self.set_commander_device_name(device)
        self.flash_binary(
            binary_path,
            adapter_ip=ip if ip_mode else None,
            serialno=serial if not ip_mode else None,
        )
        self.connect_vcom()
        self.reset_device_via_cli(
            device=device,
            adapter_ip=ip if ip_mode else None,
            serialno=serial if not ip_mode else None,
            use_ip=ip_mode,
            settle_seconds=1.0,
        )

        project_dir = getattr(self, "_last_project_dir", None)
        if needs_audio and ip_mode:
            # IP kit: lab Pi speaker plays on.m4a / off.m4a
            self.capture_and_validate_vcom_with_audio(
                application=application,
                board=board,
                build_folder=build_folder,
                project_dir=project_dir,
                project_hint=project_hint,
            )
        elif needs_audio and not ip_mode:
            # USB kit: human speaks on/off — never use Raspberry Pi
            self.capture_and_validate_vcom_with_human_audio(
                application=application,
                board=board,
                build_folder=build_folder,
                project_dir=project_dir,
                project_hint=project_hint,
            )
        else:
            self.capture_and_validate_vcom(
                application=application,
                capture_seconds=capture_seconds,
                board=board,
                build_folder=build_folder,
                project_dir=project_dir,
                project_hint=project_hint,
            )
        print("Commander flash + VCOM validation PASSED.")
        return True

    def close_commander(self):
        """
        Close Simplicity Commander opened for the current test case.

        Call this after each runTest case (before close_vscode) so the
        next case reopens a fresh Commander window.
        """
        self.__init_commander_state()
        print("Closing Simplicity Commander for next test case...")

        desktop = Desktop(backend="uia")
        closed = 0
        handles = set()

        if self.commander_window_handle is not None:
            handles.add(self.commander_window_handle)

        for window in desktop.windows():
            try:
                if not window.is_visible():
                    continue
                title = (window.window_text() or "").strip()
                if self._is_commander_title(title):
                    handles.add(window.handle)
            except UIA_TRANSIENT_ERRORS:
                continue

        for handle in list(handles):
            try:
                window = desktop.window(handle=handle)
                if not window.exists(timeout=1):
                    continue
                title = (window.window_text() or "").strip()
                print(
                    "Closing Simplicity Commander:",
                    repr(title),
                    "| Handle:",
                    handle,
                )
                try:
                    window.set_focus()
                except UIA_TRANSIENT_ERRORS:
                    pass
                try:
                    window.close()
                except UIA_TRANSIENT_ERRORS:
                    try:
                        import win32con
                        import win32gui

                        win32gui.PostMessage(handle, win32con.WM_CLOSE, 0, 0)
                    except Exception as error:
                        print("Commander close warning:", error)
                        continue
                closed += 1
            except UIA_TRANSIENT_ERRORS as error:
                print("Commander close skipped:", error)

        self.commander_window_handle = None
        if closed:
            time.sleep(1.5)
        print(f"Closed {closed} Simplicity Commander window(s).")
