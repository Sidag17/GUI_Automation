import time

from .configuration import PAGE_LOAD_TIMEOUT
from .uia_helpers import (
    UIA_TRANSIENT_ERRORS,
    element_name,
    element_type,
    is_usable,
)


class ProjectActions:
    def _find_target_ide_combo(self, window):
        """Locate the Target IDE ComboBox without a global first-match scan.

        Prefer a ComboBox near a 'Target IDE' label; fall back to a
        visible ComboBox whose current value looks like a known IDE.
        """
        known_markers = ("vs code", "cursor", "cmake", "makefile")
        labeled_candidates = []
        unmarked_candidates = []

        # Collect labels that identify the Target IDE field.
        label_parents = []
        for element in window.descendants(control_type="Text"):
            try:
                name = element_name(element).lower()
                if "target ide" not in name:
                    continue
                if not is_usable(element):
                    continue
                parent = element.parent()
                if parent is not None:
                    label_parents.append(parent)
            except UIA_TRANSIENT_ERRORS:
                continue

        for element in window.descendants(control_type="ComboBox"):
            try:
                if not (element.is_visible() and element.is_enabled()):
                    continue
                if not is_usable(element):
                    continue

                name = element_name(element)
                name_l = name.lower()
                looks_like_ide = any(
                    marker in name_l for marker in known_markers
                )

                near_label = False
                try:
                    parent = element.parent()
                    if parent is not None:
                        for label_parent in label_parents:
                            if parent == label_parent:
                                near_label = True
                                break
                            # Same container one level up (common Chromium layout).
                            if (
                                parent.parent() is not None
                                and label_parent.parent() is not None
                                and parent.parent() == label_parent.parent()
                            ):
                                near_label = True
                                break
                except UIA_TRANSIENT_ERRORS:
                    near_label = False

                if near_label and looks_like_ide:
                    labeled_candidates.append(element)
                elif looks_like_ide:
                    unmarked_candidates.append(element)
            except UIA_TRANSIENT_ERRORS:
                continue

        if labeled_candidates:
            return labeled_candidates[0]
        if unmarked_candidates:
            return unmarked_candidates[0]
        return None

    def _ide_matches(self, actual, expected):
        """True when ComboBox/option text matches the requested Target IDE."""
        actual_l = (actual or "").strip().lower()
        expected_l = (expected or "").strip().lower()
        if not actual_l or not expected_l:
            return False
        if actual_l == expected_l:
            return True

        # CMake family: accept any CMake option, never VS Code / Cursor.
        if expected_l.startswith("cmake"):
            return (
                "cmake" in actual_l
                and "vs code" not in actual_l
                and "vscode" not in actual_l
                and "cursor" not in actual_l
            )

        # VS Code family: accept VS Code (GCC) style values, never CMake.
        if expected_l.startswith("vs code") or expected_l.startswith("vscode"):
            return (
                ("vs code" in actual_l or "vscode" in actual_l)
                and "cmake" not in actual_l
            )

        return False

    def _option_match_score(self, option_name, target_ide):
        """Lower is better. None means no match."""
        name = (option_name or "").strip().lower()
        target = (target_ide or "").strip().lower()
        if not name:
            return None
        if name == target:
            return 0

        if target.startswith("cmake"):
            if "cmake" not in name:
                return None
            if any(
                bad in name
                for bad in ("vs code", "vscode", "cursor")
            ):
                return None
            if "gcc" in name or "iar" in name or "llvm" in name:
                return 1
            return 2

        if target.startswith("vs code") or target.startswith("vscode"):
            if "vs code" not in name and "vscode" not in name:
                return None
            if "cmake" in name:
                return None
            if "gcc" in name:
                return 0
            return 1

        return None

    def select_target_ide(self, target_ide):
        self._require_studio()

        print(f"Requested Target IDE: {target_ide}")

        # --------------------------------------------------------
        # STEP 1: Wait for Project Configuration
        # --------------------------------------------------------

        self._wait_for_project_configuration()

        window = self.studio.wrapper_object()

        # --------------------------------------------------------
        # STEP 2: Find Target IDE ComboBox
        # --------------------------------------------------------

        ide_combo = self._find_target_ide_combo(window)

        if ide_combo is None:
            raise RuntimeError(
                "Target IDE ComboBox was not found."
            )

        current_ide = element_name(ide_combo)

        print(f"Current Target IDE: {current_ide}")

        # --------------------------------------------------------
        # STEP 3: Already selected?
        # --------------------------------------------------------

        if self._ide_matches(current_ide, target_ide):

            print(
                f"Target IDE already selected: {current_ide}"
            )

            return

        # --------------------------------------------------------
        # STEP 4: Open dropdown
        # --------------------------------------------------------

        print(
            f"Changing Target IDE from "
            f"'{current_ide}' to '{target_ide}'"
        )

        ide_combo.click_input()

        # --------------------------------------------------------
        # STEP 5: Find dropdown option
        #
        # IMPORTANT:
        # Do NOT compare Windows handles.
        #
        # The ComboBox itself can have the same name as an option.
        # We specifically want a non-ComboBox element.
        # --------------------------------------------------------

        start_time = time.time()
        option_selected = False

        while time.time() - start_time < 15:

            window = self.studio.wrapper_object()

            candidates = []

            for element in window.descendants():

                try:

                    name = element_name(element)
                    control_type = element_type(element)
                    score = self._option_match_score(
                        name, target_ide
                    )

                    if (
                        score is not None
                        and control_type != "ComboBox"
                        and is_usable(element)
                    ):

                        candidates.append((score, element))

                        print(
                            "Possible IDE option:",
                            repr(name),
                            "| Type:",
                            control_type,
                            "| Score:",
                            score,
                        )

                except UIA_TRANSIENT_ERRORS:
                    continue

            if candidates:

                # Prefer naturally selectable controls, then best text match.
                type_priority = {
                    "ListItem": 0,
                    "DataItem": 1,
                    "Button": 2,
                    "Text": 3,
                    "Custom": 4,
                }

                candidates.sort(
                    key=lambda item: (
                        item[0],
                        type_priority.get(
                            element_type(item[1]),
                            100,
                        ),
                    )
                )

                option = candidates[0][1]

                print(
                    "Selecting IDE option:",
                    repr(element_name(option)),
                    "| Type:",
                    element_type(option)
                )

                option.click_input()
                option_selected = True
                break

            print(
                f"Waiting for IDE option '{target_ide}'..."
            )

            time.sleep(0.5)

        if not option_selected:
            raise RuntimeError(
                f"Target IDE option '{target_ide}' "
                f"was not found."
            )

        # --------------------------------------------------------
        # STEP 6: Verify selection actually changed
        # --------------------------------------------------------

        verify_deadline = time.time() + 10
        selected = False
        confirmed = ""

        while time.time() < verify_deadline:
            window = self.studio.wrapper_object()
            combo = self._find_target_ide_combo(window)
            if combo is not None:
                confirmed = element_name(combo)
                if self._ide_matches(confirmed, target_ide):
                    selected = True
                    break
            time.sleep(0.3)

        if not selected:

            raise RuntimeError(
                f"Target IDE '{target_ide}' "
                f"was clicked but selection was not confirmed. "
                f"Current value: '{confirmed}'"
            )

        # Guard: never continue a CMake build while VS Code is selected.
        if str(target_ide).lower().startswith("cmake"):
            confirmed_l = confirmed.lower()
            if "vs code" in confirmed_l or "vscode" in confirmed_l:
                raise RuntimeError(
                    "Target IDE is still VS Code after selection. "
                    "Refusing to open VS Code for a CMake CLI build."
                )

        print(
            f"Target IDE selected successfully: {confirmed}"
        )

    def finish_project_creation(self):
        self._require_studio()

        print("Waiting for FINISH button...")

        self._wait_for_project_configuration()

        finish_button = self.studio.child_window(
            title="FINISH",
            control_type="Button"
        )

        finish_button.wait(
            "exists visible enabled",
            timeout=PAGE_LOAD_TIMEOUT,
            retry_interval=1
        )

        print("FINISH button found.")

        finish_button.click_input()

        print("FINISH clicked.")

        # Wait until Project Configuration closes.
        self._wait_for_project_configuration_to_close()

    def _is_cli_target(self, target_ide):
        normalized = str(target_ide).replace(" ", "").lower()
        return (
            normalized.startswith("cmake")
            or normalized.startswith("makefile")
        )

    def _is_vscode_target(self, target_ide):
        value = str(target_ide or "").strip().lower()
        return value.startswith("vs code") or value.startswith("vscode")

    def _open_button_aliases(self, target_ide):
        """Accepted Open-button labels for the requested Target IDE."""
        normalized = str(target_ide).replace(" ", "").lower()

        if normalized.startswith("cmake"):
            # Never include VS Code / Cursor — CMake builds use CLI only.
            return (
                "Open in CLI CMake",
                "Open in CLI",
                "Open CLI CMake",
            )

        if normalized.startswith("makefile"):
            return (
                "Open in CLI Make",
                "Open in CLI",
            )

        if "cursor" in normalized:
            return ("Open in Cursor",)

        if "vscode" in normalized or "vs code" in str(target_ide).lower():
            return ("Open in VS Code",)

        return ()

    def _find_open_project_button(self, target_ide):
        aliases = {
            name.lower() for name in self._open_button_aliases(target_ide)
        }
        if not aliases:
            raise RuntimeError(
                f"Unsupported Target IDE: '{target_ide}'"
            )

        prefer_cli = self._is_cli_target(target_ide)
        prefer_vscode = self._is_vscode_target(target_ide)
        window = self.studio.wrapper_object()
        ranked = []

        for button in window.descendants(control_type="Button"):
            try:
                name = element_name(button)
                name_l = name.lower()
                automation_id = (
                    button.element_info.automation_id or ""
                ).strip()

                if automation_id != "open-in-ide-button":
                    continue
                if not (button.is_visible() and button.is_enabled()):
                    continue
                if not is_usable(button):
                    continue

                # Hard block: never click VS Code/Cursor for CLI builds.
                if prefer_cli and (
                    "vs code" in name_l
                    or "vscode" in name_l
                    or "cursor" in name_l
                ):
                    print(
                        "Ignoring non-CLI Open button:",
                        repr(name),
                    )
                    continue

                # Hard block: never click CLI for VS Code builds.
                if prefer_vscode and "cli" in name_l:
                    print(
                        "Ignoring CLI Open button for VS Code target:",
                        repr(name),
                    )
                    continue

                score = None
                if name_l in aliases:
                    score = 0
                elif prefer_cli and "cli" in name_l and "cmake" in name_l:
                    score = 1
                elif prefer_cli and "cli" in name_l:
                    score = 2
                elif prefer_vscode and (
                    "vs code" in name_l or "vscode" in name_l
                ):
                    score = 1

                if score is None:
                    continue

                ranked.append((score, button, name))
            except UIA_TRANSIENT_ERRORS:
                continue

        if not ranked:
            return None, None

        ranked.sort(key=lambda item: item[0])
        _, button, name = ranked[0]
        return button, name

    def _wait_for_open_project_button(self, target_ide, timeout=120):
        """Wait until the correct Open In button is available."""
        aliases = self._open_button_aliases(target_ide)
        prefer_cli = self._is_cli_target(target_ide)
        prefer_vscode = self._is_vscode_target(target_ide)
        start_time = time.time()

        while time.time() - start_time < timeout:
            launch_button, button_name = self._find_open_project_button(
                target_ide
            )
            if launch_button is not None:
                if prefer_cli and (
                    "vs code" in button_name.lower()
                    or "cursor" in button_name.lower()
                ):
                    raise RuntimeError(
                        f"Refusing to click '{button_name}'. "
                        "CMake verification requires 'Open in CLI CMake'."
                    )
                if prefer_vscode and "cli" in button_name.lower():
                    raise RuntimeError(
                        f"Refusing to click '{button_name}'. "
                        "VS Code verification requires 'Open in VS Code'."
                    )
                return launch_button, button_name

            print(
                "Waiting for Open button "
                f"{list(aliases)}..."
            )
            time.sleep(1)

        raise RuntimeError(
            f"Open button for '{target_ide}' was not found. "
            f"Expected one of: {list(aliases)}."
        )

    def _click_open_project_button(self, target_ide):
        """Re-resolve and click the Open In button (UI may rebuild)."""
        launch_button, button_name = self._wait_for_open_project_button(
            target_ide,
            timeout=30,
        )
        self.studio.wrapper_object().set_focus()
        launch_button.click_input()
        print(f"Clicked: {button_name}")
        return button_name

    def _recover_from_unwanted_ide(self, existing_ide_handles):
        """Close VS Code/Cursor windows that appeared after Open click."""
        new_ides = self._find_new_unwanted_ide_windows(existing_ide_handles)
        if not new_ides:
            return False

        print(
            "Unwanted IDE opened after Open in CLI CMake "
            f"({len(new_ides)} window(s)). Closing and retrying..."
        )
        self._close_unwanted_ide_windows(new_ides)

        try:
            self.studio.wrapper_object().set_focus()
        except UIA_TRANSIENT_ERRORS:
            pass

        time.sleep(0.5)
        return True

    def open_project_in_target_ide(self, target_ide):
        self._require_studio()

        print(f"Target IDE: {target_ide}")

        prefer_cli = self._is_cli_target(target_ide)
        prefer_vscode = self._is_vscode_target(target_ide)
        aliases = self._open_button_aliases(target_ide)

        print(
            "Waiting for Open button matching:",
            list(aliases),
        )

        # ========================================================
        # STEP 1
        # Wait for the correct Open In button
        # ========================================================

        launch_button, button_name = self._wait_for_open_project_button(
            target_ide,
            timeout=120,
        )
        print("Target IDE button found:", repr(button_name))

        # ========================================================
        # STEP 2 / 3
        # VS Code targets: click Open in VS Code and wait for IDE.
        # CLI targets: click Open in CLI CMake, and if VS Code /
        # Cursor opens instead, close it and retry.
        # ========================================================

        if not prefer_cli:
            existing_vscode = set()
            if prefer_vscode:
                try:
                    existing_vscode = self._snapshot_vscode_handles()
                except Exception:
                    existing_vscode = set()

            self.studio.wrapper_object().set_focus()
            launch_button.click_input()
            print(f"Clicked: {button_name}")
            print(f"Project opened using: {target_ide}")

            if prefer_vscode:
                print("Waiting for Visual Studio Code to open...")
                self.wait_for_vscode(
                    timeout=120,
                    exclude_handles=existing_vscode,
                )
                print("VS Code is ready for Silicon Labs build steps.")
            return

        max_attempts = 3
        poll_seconds = 15
        last_error = None

        for attempt in range(1, max_attempts + 1):
            existing_cli = self._snapshot_cli_handles()
            existing_ides = self._snapshot_unwanted_ide_handles()

            print(
                f"Open in CLI attempt {attempt}/{max_attempts}..."
            )
            self._click_open_project_button(target_ide)

            poll_deadline = time.time() + poll_seconds
            while time.time() < poll_deadline:
                # Prefer a successful CLI terminal as soon as it appears.
                try:
                    self.cli_window_handle = self._wait_for_cli_terminal(
                        timeout=2,
                        exclude_handles=existing_cli,
                    )
                    # CLI is ready; still dismiss stray IDE windows
                    # so they do not steal focus during the build.
                    stray = self._find_new_unwanted_ide_windows(
                        existing_ides
                    )
                    if stray:
                        print(
                            "CLI ready, but unwanted IDE also opened. "
                            "Closing stray IDE window(s)..."
                        )
                        self._close_unwanted_ide_windows(stray)
                        try:
                            self._focus_cli_input()
                        except Exception as error:
                            print(
                                "CLI refocus warning after IDE close:",
                                error,
                            )

                    print("CLI terminal ready.")
                    return
                except RuntimeError as error:
                    last_error = error

                if self._recover_from_unwanted_ide(existing_ides):
                    # Break inner poll and click Open again.
                    break

                time.sleep(0.5)
            else:
                # Neither CLI nor new unwanted IDE within poll window.
                # One more recovery check, then retry or final wait.
                if self._recover_from_unwanted_ide(existing_ides):
                    continue

                print(
                    "CLI terminal not ready yet after Open click; "
                    f"attempt {attempt}/{max_attempts}."
                )

        # Final longer wait after the last click already happened above.
        # If the last attempt closed an IDE and never re-clicked, click once
        # more before the long wait.
        print(
            "Final Open in CLI CMake attempt before long CLI wait..."
        )
        existing_cli = self._snapshot_cli_handles()
        existing_ides = self._snapshot_unwanted_ide_handles()
        self._click_open_project_button(target_ide)

        final_deadline = time.time() + 45
        while time.time() < final_deadline:
            try:
                self.cli_window_handle = self._wait_for_cli_terminal(
                    timeout=3,
                    exclude_handles=existing_cli,
                )
                stray = self._find_new_unwanted_ide_windows(existing_ides)
                if stray:
                    self._close_unwanted_ide_windows(stray)
                    try:
                        self._focus_cli_input()
                    except Exception:
                        pass
                print("CLI terminal ready.")
                return
            except RuntimeError as error:
                last_error = error

            if self._recover_from_unwanted_ide(existing_ides):
                existing_cli = self._snapshot_cli_handles()
                existing_ides = self._snapshot_unwanted_ide_handles()
                self._click_open_project_button(target_ide)
                continue

            time.sleep(0.5)

        raise RuntimeError(
            "CLI terminal did not become ready after Open in CLI CMake. "
            "VS Code/Cursor windows were closed and the Open button was "
            f"retried up to {max_attempts} times. "
            f"Last error: {last_error}"
        )