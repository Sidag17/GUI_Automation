import time

import win32clipboard
import win32con
import win32gui
from pywinauto import Desktop
from pywinauto.keyboard import send_keys

from .uia_helpers import UIA_TRANSIENT_ERRORS


# Windows Terminal (Cascadia) and classic conhost cmd.exe.
CLI_WINDOW_CLASSES = {
    "CASCADIA_HOSTING_WINDOW_CLASS",
    "ConsoleWindowClass",
}

# Top-level IDE windows that must not be used for CMake CLI builds.
# Matched against window titles only (never process-kill by default).
UNWANTED_IDE_TITLE_MARKERS = (
    "visual studio code",
    "vscode",
)


class TerminalActions:
    def run_cmake_workflow(
        self,
        build_folder="cmake_gcc",
        timeout=600
    ):

        print("Starting CMake workflow...")

        if self.cli_window_handle is None:
            print("CLI handle missing. Searching for terminal...")
            self.cli_window_handle = self._wait_for_cli_terminal(
                timeout=30
            )

        # Guarantee cmd.exe semantics for title / && / || markers.
        self._ensure_cmd_shell()

        # ========================================================
        # STEP 1
        # Enter cmake_gcc folder
        # ========================================================

        print(
            f"Changing directory to: {build_folder}"
        )

        self._send_cli_command(
            f'cd /d "{build_folder}" '
            f'&& title CMAKE_DIR_READY '
            f'|| title CMAKE_DIR_FAIL'
        )

        result = self._wait_for_terminal_title(
            success_marker="CMAKE_DIR_READY",
            failure_marker="CMAKE_DIR_FAIL",
            timeout=30
        )

        if not result:
            raise RuntimeError(
                f"Failed to enter folder: {build_folder}"
            )

        print(
            f"Successfully entered folder: "
            f"{build_folder}"
        )

        # ========================================================
        # STEP 2
        # Run CMake workflow
        # ========================================================

        print(
            "Running: "
            "cmake --workflow --preset project"
        )

        self._send_cli_command(
            "cmake --workflow --preset project "
            "&& title CMAKE_WORKFLOW_PASS "
            "|| title CMAKE_WORKFLOW_FAIL"
        )

        result = self._wait_for_terminal_title(
            success_marker="CMAKE_WORKFLOW_PASS",
            failure_marker="CMAKE_WORKFLOW_FAIL",
            timeout=int(timeout)
        )

        if not result:
            raise RuntimeError(
                "CMake workflow failed."
            )

        print(
            "CMake workflow completed successfully."
        )

        # ========================================================
        # STEP 3
        # Enter build/base folder
        # ========================================================

        print(
            "Checking generated binary folder: "
            "build/base"
        )

        self._send_cli_command(
            'cd /d ".\\build\\base" '
            '&& title BINARY_DIR_READY '
            '|| title BINARY_DIR_FAIL'
        )

        result = self._wait_for_terminal_title(
            success_marker="BINARY_DIR_READY",
            failure_marker="BINARY_DIR_FAIL",
            timeout=30
        )

        if not result:
            raise RuntimeError(
                "Build binary folder "
                "'build/base' was not found."
            )

        print(
            "Successfully entered build/base folder."
        )

        # ========================================================
        # STEP 4
        # Check whether .s37 binary exists
        # ========================================================

        print(
            "Searching for generated .s37 binary..."
        )

        self._send_cli_command(
            'dir /b *.s37 '
            '&& title S37_BINARY_FOUND '
            '|| title S37_BINARY_NOT_FOUND'
        )

        result = self._wait_for_terminal_title(
            success_marker="S37_BINARY_FOUND",
            failure_marker="S37_BINARY_NOT_FOUND",
            timeout=30
        )

        if not result:

            raise RuntimeError(
                "Cannot find the binary file. "
                "No .s37 file was generated in "
                "build/base."
            )

        # ========================================================
        # FINAL SUCCESS
        # ========================================================

        print(
            "========================================"
        )

        print(
            "AUTOMATION SUCCESSFUL"
        )

        print(
            ".s37 binary file found in build/base."
        )

        print("========================================")

        # Remember the newest matching .s37 for optional archive copy.
        try:
            from .binary_archive import find_s37_binary

            s37_path, project_dir = find_s37_binary(
                build_folder=build_folder,
            )
            self._last_s37_path = s37_path
            self._last_project_dir = project_dir
            if s37_path is not None:
                print("Resolved .s37 path:", s37_path)
        except Exception as error:
            print("Warning: could not resolve full .s37 path:", error)
            self._last_s37_path = None
            self._last_project_dir = None

        self.close_cli_terminal()

        return True

    def _snapshot_cli_handles(self):
        """Return handles of CLI windows currently visible."""
        handles = set()
        desktop = Desktop(backend="uia")
        for window in desktop.windows():
            try:
                class_name = (
                    window.element_info.class_name or ""
                ).strip()
                if class_name not in CLI_WINDOW_CLASSES:
                    continue
                if not window.is_visible():
                    continue
                handles.add(window.handle)
            except UIA_TRANSIENT_ERRORS:
                continue
        return handles

    def _is_unwanted_ide_title(self, title):
        """True when a top-level window looks like VS Code or Cursor IDE."""
        title_l = (title or "").strip().lower()
        if not title_l:
            return False

        if any(marker in title_l for marker in UNWANTED_IDE_TITLE_MARKERS):
            return True

        # Cursor IDE titles are typically "… - Cursor" or exactly "Cursor".
        # Avoid loose "cursor" substring matches in unrelated windows.
        if (
            title_l == "cursor"
            or title_l.endswith(" - cursor")
            or " - cursor - " in title_l
        ):
            return True

        return False

    def _snapshot_unwanted_ide_handles(self):
        """Return handles of visible VS Code / Cursor windows."""
        handles = set()
        desktop = Desktop(backend="uia")
        for window in desktop.windows():
            try:
                if not window.is_visible():
                    continue
                title = (window.window_text() or "").strip()
                if not self._is_unwanted_ide_title(title):
                    continue
                handles.add(window.handle)
            except UIA_TRANSIENT_ERRORS:
                continue
        return handles

    def _find_new_unwanted_ide_windows(self, exclude_handles=None):
        """Return newly appeared VS Code / Cursor window handles."""
        exclude_handles = set(exclude_handles or ())
        found = set()
        desktop = Desktop(backend="uia")
        for window in desktop.windows():
            try:
                if not window.is_visible():
                    continue
                handle = window.handle
                if handle in exclude_handles:
                    continue
                title = (window.window_text() or "").strip()
                if not self._is_unwanted_ide_title(title):
                    continue
                found.add(handle)
            except UIA_TRANSIENT_ERRORS:
                continue
        return found

    def _close_unwanted_ide_windows(self, handles):
        """Close only the given IDE windows (never Studio / CLI)."""
        if not handles:
            return 0

        desktop = Desktop(backend="uia")
        closed = 0

        for handle in list(handles):
            try:
                window = desktop.window(handle=handle)
                if not window.exists(timeout=1):
                    continue

                title = (window.window_text() or "").strip()
                print(
                    "Closing unwanted IDE window:",
                    repr(title),
                    "| Handle:",
                    handle,
                )

                try:
                    window.close()
                except UIA_TRANSIENT_ERRORS:
                    try:
                        win32gui.PostMessage(handle, win32con.WM_CLOSE, 0, 0)
                    except Exception as error:
                        print(
                            "Unable to close unwanted IDE window:",
                            error,
                        )
                        continue

                closed += 1
            except UIA_TRANSIENT_ERRORS as error:
                print(
                    "Unwanted IDE close skipped:",
                    error,
                )

        if closed:
            time.sleep(1.0)

        return closed

    def _terminal_input_area(self, window):
        """Return TermControl when present, else the window itself."""
        try:
            for element in window.descendants():
                try:
                    if (
                        element.element_info.control_type == "Text"
                        and element.element_info.class_name == "TermControl"
                        and element.is_visible()
                    ):
                        return element
                except UIA_TRANSIENT_ERRORS:
                    continue
        except UIA_TRANSIENT_ERRORS:
            pass
        return window

    def _score_cli_window(
        self,
        window,
        title,
        class_name,
        foreground_handle,
        exclude_handles,
    ):
        title_l = (title or "").lower()

        # Never treat VS Code / Cursor as the build CLI.
        if any(
            marker in title_l
            for marker in (
                "visual studio code",
                "vscode",
                "cursor",
            )
        ):
            return -1

        score = 0

        if class_name == "CASCADIA_HOSTING_WINDOW_CLASS":
            score += 25
        elif class_name == "ConsoleWindowClass":
            score += 20

        if "cmd.exe" in title_l:
            score += 50
        if "cmake" in title_l:
            score += 30
        if "simplicity" in title_l:
            score += 20
        if "command prompt" in title_l:
            score += 25

        # Prefer a newly opened host window. Same-handle reuse (new WT tab
        # inside an already-open Terminal) remains allowed as a fallback.
        if exclude_handles:
            if window.handle in exclude_handles:
                score -= 30
            else:
                score += 40

        if window.handle == foreground_handle:
            score += 10

        try:
            rect = window.rectangle()
            if rect.width() > 0 and rect.height() > 0:
                score += 10
        except UIA_TRANSIENT_ERRORS:
            pass

        return score

    def _wait_for_cli_terminal(
        self,
        timeout=30,
        exclude_handles=None,
    ):
        print(
            "Searching for visible CLI terminal "
            "(Windows Terminal or classic cmd)..."
        )

        exclude_handles = set(exclude_handles or ())
        desktop = Desktop(backend="uia")
        start_time = time.time()

        while time.time() - start_time < timeout:

            foreground_handle = win32gui.GetForegroundWindow()
            candidates = []

            for window in desktop.windows():
                try:
                    class_name = (
                        window.element_info.class_name or ""
                    ).strip()
                    title = (window.window_text() or "").strip()

                    if class_name not in CLI_WINDOW_CLASSES:
                        continue
                    if not window.is_visible():
                        continue

                    input_area = self._terminal_input_area(window)
                    if input_area is None:
                        continue

                    score = self._score_cli_window(
                        window,
                        title,
                        class_name,
                        foreground_handle,
                        exclude_handles,
                    )
                    if score < 0:
                        continue

                    candidates.append(
                        (score, window, input_area)
                    )

                except UIA_TRANSIENT_ERRORS:
                    continue

            if candidates:
                candidates.sort(key=lambda item: item[0], reverse=True)
                score, terminal_window, terminal_area = candidates[0]

                print(
                    "CLI terminal found:",
                    repr(terminal_window.window_text()),
                    "| Class:",
                    terminal_window.element_info.class_name,
                    "| Handle:",
                    terminal_window.handle,
                    "| Score:",
                    score,
                )

                terminal_window.set_focus()
                time.sleep(0.3)
                try:
                    terminal_area.click_input()
                except UIA_TRANSIENT_ERRORS:
                    pass
                time.sleep(0.3)

                return terminal_window.handle

            print("CLI terminal not ready yet...")
            time.sleep(0.5)

        raise RuntimeError(
            "No usable CLI terminal was found. "
            "Expected Windows Terminal or classic Command Prompt "
            "after clicking 'Open in CLI CMake'. "
            "VS Code windows are ignored on purpose."
        )

    def _set_clipboard_text(self, text):
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(
                win32con.CF_UNICODETEXT,
                str(text),
            )
        finally:
            win32clipboard.CloseClipboard()

    def _paste_and_enter(self):
        # Clipboard paste avoids send_keys mangling &, |, quotes.
        send_keys("^v")
        time.sleep(0.15)
        send_keys("{ENTER}")

    def _focus_cli_input(self):
        if self.cli_window_handle is None:
            raise RuntimeError(
                "CLI terminal handle is not available."
            )

        desktop = Desktop(backend="uia")

        try:
            terminal_window = desktop.window(
                handle=self.cli_window_handle
            )
            terminal_window.wait(
                "exists visible",
                timeout=10,
                retry_interval=0.5,
            )
        except Exception as error:
            raise RuntimeError(
                "Stored CLI terminal is no longer available: "
                f"{error}"
            ) from error

        terminal_area = self._terminal_input_area(terminal_window)
        if terminal_area is None:
            raise RuntimeError(
                "Could not find an input area in the CLI terminal."
            )

        terminal_window.set_focus()
        time.sleep(0.2)
        try:
            win32gui.SetForegroundWindow(self.cli_window_handle)
        except Exception:
            pass
        time.sleep(0.2)

        try:
            terminal_area.click_input()
        except UIA_TRANSIENT_ERRORS:
            pass
        time.sleep(0.2)

        return terminal_window

    def _ensure_cmd_shell(self):
        """Force cmd.exe so title/&&/|| markers work on every PC."""
        print("Ensuring CLI session is cmd.exe...")
        self._focus_cli_input()

        # If Studio opened PowerShell/pwsh as the default WT profile,
        # start cmd. Harmless if already in cmd.
        self._set_clipboard_text("cmd /d")
        self._paste_and_enter()
        time.sleep(0.8)

        self._send_cli_command(
            "title STUDIO_CLI_READY"
        )
        ready = self._wait_for_terminal_title(
            success_marker="STUDIO_CLI_READY",
            failure_marker="STUDIO_CLI_FAIL",
            timeout=15,
        )
        if not ready:
            raise RuntimeError(
                "Unable to prepare cmd.exe in the CLI terminal."
            )
        print("cmd.exe CLI session is ready.")

    def _send_cli_command(self, command):
        print(f"Sending command: {command}")

        if self.cli_window_handle is None:
            print(
                "CLI handle not stored. "
                "Searching for terminal..."
            )
            self.cli_window_handle = self._wait_for_cli_terminal(
                timeout=30
            )

        self._focus_cli_input()

        try:
            self._set_clipboard_text(command)
            self._paste_and_enter()
        except Exception as error:
            print(
                "Clipboard paste failed, falling back to send_keys:",
                error,
            )
            send_keys(
                str(command),
                with_spaces=True,
                pause=0.01,
            )
            send_keys("{ENTER}")

        print("Command submitted successfully.")
        time.sleep(0.5)

    def close_cli_terminal(self):
        """
        Close the CLI tab opened by Simplicity Studio.

        This method is safe to call even if no terminal
        is currently open.
        """

        if self.cli_window_handle is None:
            print("No CLI terminal to close.")
            return

        print("Closing CLI terminal...")

        desktop = Desktop(backend="uia")

        try:
            terminal_window = desktop.window(
                handle=self.cli_window_handle
            )

            if not terminal_window.exists():
                print("CLI terminal is already closed.")
                self.cli_window_handle = None
                return

            terminal_window.set_focus()
            time.sleep(0.3)

            close_tab_button = terminal_window.child_window(
                title="Close Tab",
                control_type="Button",
                auto_id="CloseButton",
            )

            if close_tab_button.exists(timeout=2):
                close_tab_button.click_input()
                print("CLI terminal tab closed.")
            else:
                print(
                    "Close Tab button not found. "
                    "Closing terminal window."
                )
                terminal_window.close()

        except Exception as error:
            print(
                "Warning: unable to close CLI terminal:",
                error,
            )

        finally:
            self.cli_window_handle = None
            print("CLI terminal state reset.")

    def _wait_for_terminal_title(
        self,
        success_marker,
        failure_marker,
        timeout,
    ):
        if self.cli_window_handle is None:
            raise RuntimeError(
                "CLI terminal handle is not available."
            )

        desktop = Desktop(backend="uia")

        print(
            f"Waiting for terminal result: "
            f"{success_marker}"
        )

        start_time = time.time()

        while time.time() - start_time < timeout:
            try:
                terminal_window = desktop.window(
                    handle=self.cli_window_handle
                )

                title = (
                    terminal_window.window_text() or ""
                ).strip()

                # Windows Terminal often prefixes the tab title.
                if success_marker in title:
                    print(f"Success detected: {success_marker}")
                    return True

                if failure_marker in title:
                    print(f"Failure detected: {failure_marker}")
                    return False

            except Exception as error:
                print("Unable to read terminal title:", error)

            time.sleep(0.5)

        raise RuntimeError(
            f"Terminal command did not finish "
            f"within {timeout} seconds."
        )
