"""VS Code + Silicon Labs extension build automation."""

import re
import time

from pywinauto import Desktop
from pywinauto.mouse import click, move

from .binary_archive import find_s37_binary
from .configuration import V6_WORKSPACE_PATH
from .uia_helpers import (
    UIA_TRANSIENT_ERRORS,
    element_auto_id,
    element_name,
    element_type,
    is_usable,
    iter_descendants,
)

# Strong SI / compiler failure markers (safe on filtered build-log text).
BUILD_FAILURE_STRONG_RE = re.compile(
    r"(?:"
    r"ninja:\s*build stopped:\s*subcommand failed"
    r"|\[error\]\s*Error:\s*Command failed"
    r"|fatal error:"
    r"|compilation terminated"
    r"|error generated\."
    r"|build stopped:\s*subcommand failed"
    r")",
    re.IGNORECASE,
)

# Ninja object failure: uppercase FAILED: (case-sensitive).
# Do NOT use IGNORECASE — UI text like "failed:" caused false FAIL.
# Allow mid-chunk matches; UIA often omits clean line starts.
BUILD_FAILURE_NINJA_FAILED_RE = re.compile(
    r"FAILED:\s+\S"
)

# Keep only chunks that look like build Output, not random VS Code UI.
_BUILD_LOG_HINTS = (
    "[info]",
    "[error]",
    "[warning]",
    "cmake",
    "ninja",
    "building ",
    "linking ",
    "fatal error",
    "compilation terminated",
    "command failed",
    "was successful",
    "build of project",
    "preset cmake",
    "--build",
    "arm-none-eabi",
    "clang++",
    "error generated",
    "file not found",
    "subcommand failed",
)
_BUILD_LOG_TIMESTAMP_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}"
)

# Multi-app SI Output sections look like:
#   AI/ML - SoC Wi-Fi UDP LED Switch FreeRTOS SiWG917:
# Prefer AI/ML headers so cmake lines like "Preset CMake variables:"
# are not treated as app sections (which dropped pre-header fail lines).
APP_SECTION_HEADER_RE = re.compile(
    r"^(?P<name>AI/ML\s*[-–].{2,120}?)\s*:\s*$"
)

# Ignore fail-fast for a short window after Build click (UI settle).
BUILD_FAILURE_GRACE_SECONDS = 20

# When fail_hint stays false, dump a short Output sample this often.
BUILD_OUTPUT_DEBUG_EVERY_SECONDS = 30


class VSCodeIdeActions:
    def __init_vscode_state(self):
        if not hasattr(self, "vscode_window_handle"):
            self.vscode_window_handle = None

    def _is_vscode_title(self, title):
        title_l = (title or "").strip().lower()
        if not title_l:
            return False
        if "visual studio code" in title_l:
            return True
        if title_l.endswith(" - code") or " - code - " in title_l:
            return True
        return False

    def _snapshot_vscode_handles(self):
        handles = set()
        desktop = Desktop(backend="uia")
        for window in desktop.windows():
            try:
                if not window.is_visible():
                    continue
                if self._is_vscode_title(window.window_text()):
                    handles.add(window.handle)
            except UIA_TRANSIENT_ERRORS:
                continue
        return handles

    def _get_vscode_window(self):
        self.__init_vscode_state()
        desktop = Desktop(backend="uia")

        if self.vscode_window_handle is not None:
            try:
                window = desktop.window(handle=self.vscode_window_handle)
                if window.exists(timeout=1) and window.is_visible():
                    return window
            except UIA_TRANSIENT_ERRORS:
                self.vscode_window_handle = None

        candidates = []
        for window in desktop.windows():
            try:
                if not window.is_visible():
                    continue
                title = (window.window_text() or "").strip()
                if not self._is_vscode_title(title):
                    continue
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
        self.vscode_window_handle = chosen.handle
        return desktop.window(handle=chosen.handle)

    def wait_for_vscode(self, timeout=120, exclude_handles=None):
        self.__init_vscode_state()
        exclude_handles = set(exclude_handles or ())
        print("Waiting for Visual Studio Code...")
        desktop = Desktop(backend="uia")
        start = time.time()

        while time.time() - start < timeout:
            ranked = []
            for window in desktop.windows():
                try:
                    if not window.is_visible():
                        continue
                    title = (window.window_text() or "").strip()
                    if not self._is_vscode_title(title):
                        continue
                    handle = window.handle
                    score = 10
                    if exclude_handles:
                        if handle in exclude_handles:
                            score -= 5
                        else:
                            score += 20
                    ranked.append((score, window, title, handle))
                except UIA_TRANSIENT_ERRORS:
                    continue

            if ranked:
                ranked.sort(key=lambda item: item[0], reverse=True)
                _, window, title, handle = ranked[0]
                self.vscode_window_handle = handle
                try:
                    window.set_focus()
                except UIA_TRANSIENT_ERRORS:
                    pass
                print("VS Code ready:", repr(title), "| Handle:", handle)
                return handle

            print("VS Code not ready yet...")
            time.sleep(1)

        raise RuntimeError("Visual Studio Code did not open in time.")

    def _silicon_labs_view_visible(self, vscode, project_hint=None):
        """SI view is open only when the side-panel project row is visible."""
        project, project_name = self._find_si_project_row(
            vscode, project_hint=project_hint
        )
        if project is not None:
            print("SI project row visible:", repr(project_name))
            return True
        return False

    def _find_si_activity_button(self, vscode):
        """Find the Si icon on the far-left VS Code activity bar."""
        window = vscode.wrapper_object()
        ranked = []

        for element in iter_descendants(window):
            try:
                name = element_name(element)
                name_l = name.lower().strip()
                control_type = element_type(element)
                if not is_usable(element):
                    continue

                if name_l not in {"silicon labs", "si", "silabs"} and (
                    "silicon labs" not in name_l
                ):
                    continue

                rect = element.rectangle()
                if rect.left > 90:
                    continue
                if rect.width() > 90 or rect.height() > 90:
                    continue

                type_priority = {
                    "Button": 0,
                    "ListItem": 1,
                    "TreeItem": 2,
                    "TabItem": 3,
                    "Text": 4,
                }
                if control_type not in type_priority:
                    continue

                ranked.append(
                    (
                        type_priority[control_type],
                        rect.top,
                        element,
                        name,
                        control_type,
                    )
                )
            except UIA_TRANSIENT_ERRORS:
                continue

        if not ranked:
            return None, None, None

        ranked.sort(key=lambda item: (item[0], item[1]))
        return ranked[0][2], ranked[0][3], ranked[0][4]

    def ensure_silicon_labs_view_open(self, timeout=90, project_hint=None):
        self.__init_vscode_state()
        print("Checking Silicon Labs (Si) view...")

        vscode = self._get_vscode_window()
        if vscode is None:
            raise RuntimeError("VS Code window is not available.")

        vscode.wrapper_object().set_focus()
        time.sleep(0.5)

        if self._silicon_labs_view_visible(vscode, project_hint=project_hint):
            print("Silicon Labs view already open. Not clicking Si again.")
            return True

        print("Silicon Labs view not visible. Clicking Si activity icon...")
        start = time.time()
        clicked_once = False

        while time.time() - start < timeout:
            vscode = self._get_vscode_window()
            if vscode is None:
                time.sleep(0.5)
                continue

            if self._silicon_labs_view_visible(vscode, project_hint=project_hint):
                print("Silicon Labs view is open.")
                return True

            target, name, control_type = self._find_si_activity_button(vscode)
            if target is None:
                print("Si activity-bar icon not found yet...")
                time.sleep(1)
                continue

            print(
                "Clicking Si activity icon:",
                repr(name),
                "| Type:",
                control_type,
            )
            try:
                vscode.wrapper_object().set_focus()
                target.click_input()
                clicked_once = True
            except UIA_TRANSIENT_ERRORS as error:
                print("Si click warning:", error)

            time.sleep(1.5)

            if self._silicon_labs_view_visible(vscode, project_hint=project_hint):
                print("Silicon Labs view is open.")
                return True

            if clicked_once:
                print("SI panel not visible after click; retrying Si icon...")
                try:
                    target.click_input()
                except UIA_TRANSIENT_ERRORS:
                    pass
                time.sleep(1.5)

            print("Waiting for Silicon Labs project panel...")
            time.sleep(1)

        raise RuntimeError(
            "Could not open Silicon Labs (Si) activity view in VS Code. "
            "Project row never became visible in the left SI panel."
        )

    def _find_si_project_row(self, vscode, project_hint=None):
        """Find project row in Silicon Labs side panel only."""
        window = vscode.wrapper_object()
        hints = []
        if project_hint:
            hints.append(str(project_hint).lower())
        hints.extend(
            [
                "aiml_soc_blink",
                "aiml_soc",
            ]
        )

        ranked = []
        for element in iter_descendants(window):
            try:
                name = element_name(element)
                name_l = name.lower().strip()
                control_type = element_type(element)

                if not name_l or not is_usable(element):
                    continue

                if "visual studio code" in name_l:
                    continue
                if "readme.md" in name_l:
                    continue
                if name_l.endswith(" - code"):
                    continue
                if ".pintool" in name_l:
                    continue

                try:
                    rect = element.rectangle()
                    if rect.width() > 700 or rect.height() > 80:
                        continue
                    if rect.left > 700:
                        continue
                except UIA_TRANSIENT_ERRORS:
                    continue

                score = None
                for index, hint in enumerate(hints):
                    if hint and hint in name_l:
                        score = index
                        break

                if score is None and "v6_workspace" in name_l:
                    score = 40

                if score is None:
                    continue

                type_priority = {
                    "TreeItem": 0,
                    "ListItem": 1,
                    "DataItem": 2,
                    "Button": 3,
                    "Text": 8,
                }
                if control_type not in type_priority:
                    continue

                ranked.append(
                    (
                        score,
                        type_priority.get(control_type, 100),
                        element,
                        name,
                    )
                )
            except UIA_TRANSIENT_ERRORS:
                continue

        if not ranked:
            return None, None

        ranked.sort(key=lambda item: (item[0], item[1]))
        return ranked[0][2], ranked[0][3]

    def _hover_element(self, element):
        try:
            element.scroll_into_view()
        except Exception:
            pass

        rect = element.rectangle()
        x = int(rect.right - 40)
        if x <= rect.left:
            x = int((rect.left + rect.right) / 2)
        y = int((rect.top + rect.bottom) / 2)
        move(coords=(x, y))
        time.sleep(1.0)

    def _is_si_build_button_name(self, name):
        """Accept only Silicon Labs hammer Build, not Copilot/Agent."""
        name_l = (name or "").strip().lower()
        if not name_l:
            return False

        bad = (
            "agent",
            "copilot",
            "chat",
            "task",
            "workspace",
            "clean",
            "rebuild",
            "debug",
            "flash",
            "run",
        )
        if any(token in name_l for token in bad):
            return False

        if name_l == "build":
            return True
        if name_l in {"build project", "build binary", "build binaries"}:
            return True
        return False

    def _find_build_button(self, vscode, near_element=None):
        """Find SI Build hammer near the hovered project row."""
        window = vscode.wrapper_object()
        ranked = []

        near_rect = None
        if near_element is not None:
            try:
                near_rect = near_element.rectangle()
            except UIA_TRANSIENT_ERRORS:
                near_rect = None

        for element in iter_descendants(window):
            try:
                name = element_name(element)
                control_type = element_type(element)
                if not self._is_si_build_button_name(name):
                    continue
                if not is_usable(element):
                    continue

                type_priority = {
                    "Button": 0,
                    "MenuItem": 1,
                    "ListItem": 2,
                    "Text": 5,
                }
                if control_type not in type_priority:
                    continue

                distance_score = 50
                if near_rect is not None:
                    try:
                        rect = element.rectangle()
                        cy = (rect.top + rect.bottom) / 2
                        row_cy = (near_rect.top + near_rect.bottom) / 2
                        vertical_gap = abs(cy - row_cy)
                        if vertical_gap > 60:
                            continue
                        if rect.left < near_rect.left - 20:
                            continue
                        distance_score = int(vertical_gap)
                    except UIA_TRANSIENT_ERRORS:
                        continue

                ranked.append(
                    (
                        type_priority[control_type],
                        distance_score,
                        element,
                        name,
                    )
                )
            except UIA_TRANSIENT_ERRORS:
                continue

        if not ranked:
            return None, None

        ranked.sort(key=lambda item: (item[0], item[1]))
        return ranked[0][2], ranked[0][3]

    def click_si_project_build(self, project_hint=None, timeout=90):
        self.__init_vscode_state()
        print("Preparing to click Silicon Labs Build (hammer)...")

        vscode = self._get_vscode_window()
        if vscode is None:
            raise RuntimeError("VS Code window is not available.")

        self.ensure_silicon_labs_view_open(project_hint=project_hint)

        start = time.time()
        last_project = None

        while time.time() - start < timeout:
            vscode = self._get_vscode_window()
            project, project_name = self._find_si_project_row(
                vscode, project_hint=project_hint
            )
            if project is None:
                print(
                    "Silicon Labs project row not found yet "
                    f"(looking for {project_hint!r} in left SI panel)..."
                )
                time.sleep(1)
                continue

            last_project = project_name
            print("Hovering SI project row:", repr(project_name))
            try:
                vscode.wrapper_object().set_focus()
                try:
                    project.click_input()
                except UIA_TRANSIENT_ERRORS:
                    pass
                self._hover_element(project)
            except Exception as error:
                print("Hover warning:", error)

            build_btn, build_name = self._find_build_button(
                vscode, near_element=project
            )
            if build_btn is None:
                print(
                    "SI Build hammer not visible yet after hover. Retrying..."
                )
                time.sleep(1)
                continue

            print("Clicking SI Build hammer:", repr(build_name))
            try:
                build_btn.click_input()
            except UIA_TRANSIENT_ERRORS:
                rect = build_btn.rectangle()
                x = int((rect.left + rect.right) / 2)
                y = int((rect.top + rect.bottom) / 2)
                move(coords=(x, y))
                click(coords=(x, y))

            print("SI Build clicked for project:", repr(project_name))
            return True

        raise RuntimeError(
            "Could not click Silicon Labs Build (hammer) icon. "
            f"Last project seen: {last_project!r}. "
            "Make sure Silicon Labs side panel shows the project row."
        )

    def _find_s37_in_binaries(self, project_hint=None, build_folder=None):
        """
        Find *.s37 in known Studio output folders under the lab workspace:

        1) <project>/Binaries/<cmake_gcc|cmake_llvm>/default_config/
        2) <project>/<cmake_gcc|cmake_llvm>/build/base/
        """
        s37_path, project_dir = find_s37_binary(
            workspace_path=V6_WORKSPACE_PATH,
            build_folder=build_folder,
            project_hint=project_hint,
        )
        if s37_path is not None:
            print("Checking folder:", s37_path.parent)
        return s37_path, project_dir

    def _looks_like_build_log(self, text):
        """True when text resembles SI/CMake/ninja Output, not random UI."""
        if not text:
            return False
        if "FAILED:" in text:
            return True
        if _BUILD_LOG_TIMESTAMP_RE.search(text):
            return True
        text_l = text.lower()
        return any(hint in text_l for hint in _BUILD_LOG_HINTS)

    def _element_text_candidates(self, element):
        """Yield Name / value / window_text / texts() strings from one UIA node."""
        name = element_name(element)
        if name:
            yield name

        for attr in ("get_value", "window_text"):
            getter = getattr(element, attr, None)
            if getter is None:
                continue
            try:
                extra = (getter() or "").strip()
            except Exception:
                continue
            if extra:
                yield extra

        texts_fn = getattr(element, "texts", None)
        if texts_fn is None:
            return
        try:
            parts = texts_fn() or []
        except Exception:
            return
        joined = "\n".join(
            part.strip() for part in parts if isinstance(part, str) and part.strip()
        )
        if joined:
            yield joined

    def _collect_vscode_output_text(self, vscode):
        """
        Collect build-log-like Output text from VS Code UIA tree.

        Prefers the longest Document/Edit value (full Output body) when
        present; otherwise joins filtered descendant Name/value chunks.
        """
        try:
            window = vscode.wrapper_object()
        except UIA_TRANSIENT_ERRORS:
            return ""

        chunks = []
        seen = set()
        best_document = ""

        for element in iter_descendants(window):
            try:
                ctrl = (element_type(element) or "").lower()
                auto_id = (element_auto_id(element) or "").lower()
                prefer_document = ctrl in {
                    "document",
                    "edit",
                    "text",
                } or "output" in auto_id

                for text in self._element_text_candidates(element):
                    body = text.strip()
                    if not body or not self._looks_like_build_log(body):
                        continue
                    if prefer_document and len(body) > len(best_document):
                        best_document = body
                    if body not in seen:
                        seen.add(body)
                        chunks.append(body)
            except UIA_TRANSIENT_ERRORS:
                continue

        # Full Output document is more reliable than scattered Name nodes.
        if best_document and len(best_document) >= 80:
            return best_document
        return "\n".join(chunks)

    def _split_build_output_by_app(self, output):
        """Split multi-app SI Build Output into {app_name: section_text}."""
        sections = {}
        current = None
        preamble = []

        for line in (output or "").splitlines():
            match = APP_SECTION_HEADER_RE.match(line.strip())
            if match:
                current = match.group("name").strip()
                sections.setdefault(current, [])
                continue
            if current is not None:
                sections[current].append(line)
            else:
                preamble.append(line)

        result = {
            name: "\n".join(lines)
            for name, lines in sections.items()
        }
        # Keep pre-header lines so failure markers above the first
        # AI/ML section are not discarded.
        if preamble and result:
            result["(preamble)"] = "\n".join(preamble)
        return result

    def _section_has_build_failure(self, text):
        """Detect real compile/SI failures; ignore UI 'failed:' noise."""
        body = text or ""
        strong = BUILD_FAILURE_STRONG_RE.search(body)
        if strong:
            return True, strong.group(0)
        ninja_failed = BUILD_FAILURE_NINJA_FAILED_RE.search(body)
        if ninja_failed:
            return True, ninja_failed.group(0)
        return False, ""

    def _evaluate_multi_app_build(self, output):
        """
        Evaluate SI Build Output for any number of applications.

        Always also checks the full collected text so failure markers are
        not lost when app-section splitting is incomplete.

        Returns:
            overall: "PASSED" | "FAILED"
            per_app: {app_name: "PASSED"|"FAILED"}
            evidence: short failure snippet / pattern when FAILED
        """
        sections = self._split_build_output_by_app(output)

        if not sections:
            failed, evidence = self._section_has_build_failure(output)
            status = "FAILED" if failed else "PASSED"
            return status, {"(entire output)": status}, evidence

        per_app = {}
        evidence_parts = []
        for name, body in sections.items():
            failed, evidence = self._section_has_build_failure(body)
            per_app[name] = "FAILED" if failed else "PASSED"
            if failed:
                evidence_parts.append(f"{name}: {evidence}")

        # Safety net: section bodies may omit markers that appear in the
        # full joined Output (UIA chunk order / truncated Names).
        full_failed, full_evidence = self._section_has_build_failure(output)
        if full_failed and not evidence_parts:
            per_app["(entire output)"] = "FAILED"
            evidence_parts.append(f"(entire output): {full_evidence}")

        overall = (
            "FAILED"
            if any(status == "FAILED" for status in per_app.values())
            else "PASSED"
        )
        return overall, per_app, "; ".join(evidence_parts)

    def _output_has_build_success(self, vscode, project_hint=None):
        """True when Output contains build success text."""
        try:
            window = vscode.wrapper_object()
        except UIA_TRANSIENT_ERRORS:
            return False, ""

        hint = (project_hint or "").strip().lower()
        success_marker = "was successful"
        prefix = "build of project"

        for element in iter_descendants(window):
            try:
                name = element_name(element)
                if not name:
                    continue
                text = name.strip()
                text_l = text.lower()

                if prefix not in text_l or success_marker not in text_l:
                    continue

                if hint and hint not in text_l:
                    pass

                if "build of project" in text_l and "was successful" in text_l:
                    return True, text
            except UIA_TRANSIENT_ERRORS:
                continue

        return False, ""

    def _output_has_build_failure(self, vscode, project_hint=None):
        """
        True when Output shows a compile/SI build failure for any app.

        Works for 1..N applications in the Output panel. If any app
        section matches failure patterns, overall result is FAILED.
        Always returns collected output text (even when not failed) so
        the wait loop can dump a debug sample.
        """
        output = self._collect_vscode_output_text(vscode)
        if not output:
            return False, "", {}, ""

        overall, per_app, evidence = self._evaluate_multi_app_build(output)
        if overall != "FAILED":
            return False, "", per_app, output

        hint = (project_hint or "").strip().lower()
        if hint:
            # Prefer reporting the matching app section when hint is known.
            for name, status in per_app.items():
                if status == "FAILED" and hint in name.lower():
                    return True, evidence or name, per_app, output

        failed_apps = [
            name for name, status in per_app.items() if status == "FAILED"
        ]
        detail = evidence or (", ".join(failed_apps) if failed_apps else "")
        return True, detail, per_app, output

    def _output_debug_snippet(self, output, max_chars=500):
        """Short tail of collected Output for wait-loop diagnostics."""
        text = (output or "").strip()
        if not text:
            return "(empty)"
        if len(text) <= max_chars:
            return text
        return "..." + text[-max_chars:]

    def _open_silicon_labs_output_channel(self):
        """Best-effort: show Output panel (Ctrl+Shift+U)."""
        try:
            from pywinauto.keyboard import send_keys

            vscode = self._get_vscode_window()
            if vscode is None:
                return
            vscode.wrapper_object().set_focus()
            time.sleep(0.2)
            send_keys("^+u")
            time.sleep(0.8)
        except Exception as error:
            print("Output panel open warning:", error)

    def run_vscode_si_build(
        self,
        project_hint=None,
        build_timeout=900,
        build_folder=None,
    ):
        """
        VS Code SI build + PASS/FAIL rules:

        FAIL (after short grace) if filtered Output shows real failure:
          FAILED: <path> (case-sensitive ninja marker),
          fatal error:, compilation terminated, error generated.,
          ninja: build stopped: subcommand failed,
          [error] Error: Command failed
          (any number of applications — one failure => overall FAILED;
           full Output text is also scanned as a safety net)

        PASS only if BOTH are true:
        1) Output contains: Build of Project <name> was successful.
        2) *.s37 exists under known binary folders.
        """
        self.__init_vscode_state()
        print("Starting VS Code Silicon Labs build verification...")

        if self._get_vscode_window() is None:
            self.wait_for_vscode(timeout=120)

        self.ensure_silicon_labs_view_open(project_hint=project_hint)
        self.click_si_project_build(project_hint=project_hint)

        print(
            "Build started. Waiting for success/.s37 "
            "(or fail-fast on real Output errors)..."
        )
        self._open_silicon_labs_output_channel()

        start = time.time()
        last_success_text = ""
        saw_success = False
        s37_path = None
        project_dir = None
        last_failure_detail = ""
        last_per_app = {}
        last_output = ""
        last_debug_dump_at = 0.0
        last_output_reopen_at = 0.0

        while time.time() - start < build_timeout:
            elapsed = time.time() - start
            vscode = self._get_vscode_window()
            saw_failure = False
            failure_detail = ""
            collected_output = ""

            if vscode is not None:
                saw_success, last_success_text = self._output_has_build_success(
                    vscode, project_hint=project_hint
                )
                (
                    saw_failure,
                    failure_detail,
                    per_app,
                    collected_output,
                ) = self._output_has_build_failure(
                    vscode, project_hint=project_hint
                )
                if per_app:
                    last_per_app = per_app
                if collected_output:
                    last_output = collected_output

            s37_path, project_dir = self._find_s37_in_binaries(
                project_hint=project_hint,
                build_folder=build_folder,
            )

            print(
                "Status:",
                f"success_msg={saw_success}",
                f"s37={'yes' if s37_path else 'no'}",
                f"fail_hint={bool(saw_failure)}",
                f"apps={len(last_per_app) if last_per_app else 0}",
                f"out_chars={len(collected_output or '')}",
            )
            if last_success_text:
                print("Output match:", repr(last_success_text))
            if s37_path:
                print("Found .s37:", s37_path)

            # Success + binary wins over stale failure text in Output.
            if saw_success and s37_path is not None:
                print("")
                print("=" * 70)
                print("BUILD VALIDATION PASSED")
                print("Success message:", last_success_text)
                print("Project dir:", project_dir)
                print("s37 file:", s37_path)
                print("=" * 70)
                self._last_s37_path = s37_path
                self._last_project_dir = project_dir
                return True

            # Grace avoids first-poll UI noise; after that fail-fast.
            if saw_failure and elapsed >= BUILD_FAILURE_GRACE_SECONDS:
                last_failure_detail = failure_detail
                print("")
                print("=" * 70)
                print("BUILD VALIDATION FAILED")
                if last_per_app:
                    for app_name, status in last_per_app.items():
                        print(f"  {app_name}: {status}")
                if last_failure_detail:
                    print("Failure evidence:", last_failure_detail)
                print("=" * 70)
                raise RuntimeError(
                    "VS Code SI build validation FAILED. "
                    "Detected compile/SI Output failure"
                    + (
                        f" ({last_failure_detail})"
                        if last_failure_detail
                        else ""
                    )
                    + "."
                )
            if saw_failure and elapsed < BUILD_FAILURE_GRACE_SECONDS:
                print(
                    "Ignoring early failure candidate during grace "
                    f"({elapsed:.0f}s < {BUILD_FAILURE_GRACE_SECONDS}s): "
                    f"{failure_detail!r}"
                )

            # After grace, if still no fail_hint, dump Output sample and
            # periodically re-open the Output panel (wrong channel / stale UIA).
            if (
                not saw_failure
                and elapsed >= BUILD_FAILURE_GRACE_SECONDS
                and (elapsed - last_debug_dump_at)
                >= BUILD_OUTPUT_DEBUG_EVERY_SECONDS
            ):
                last_debug_dump_at = elapsed
                print(
                    "Output debug sample "
                    f"(no fail_hint yet, {elapsed:.0f}s):"
                )
                print(self._output_debug_snippet(last_output))
                if (elapsed - last_output_reopen_at) >= BUILD_OUTPUT_DEBUG_EVERY_SECONDS:
                    last_output_reopen_at = elapsed
                    self._open_silicon_labs_output_channel()

            time.sleep(5)

        details = []
        if last_failure_detail:
            details.append(f"Output failure: {last_failure_detail}")
        if not saw_success:
            details.append(
                "Missing Output message like "
                "'Build of Project <name> was successful.'"
            )
        if s37_path is None:
            details.append(
                "Missing *.s37 under Binaries/cmake_*/default_config/ "
                "or cmake_*/build/base/"
            )
        if last_output:
            details.append(
                "Last Output sample: "
                + self._output_debug_snippet(last_output, max_chars=300)
            )

        raise RuntimeError(
            "VS Code SI build validation FAILED. "
            + " | ".join(details)
        )

    def close_vscode(self):
        """
        Close Visual Studio Code opened for the current test case.

        Call this after each VS Code build case so the next case
        does not reuse the previous project window.
        """
        self.__init_vscode_state()
        print("Closing Visual Studio Code for next test case...")

        desktop = Desktop(backend="uia")
        closed = 0
        handles = set()

        if self.vscode_window_handle is not None:
            handles.add(self.vscode_window_handle)

        for window in desktop.windows():
            try:
                if not window.is_visible():
                    continue
                title = (window.window_text() or "").strip()
                if self._is_vscode_title(title):
                    handles.add(window.handle)
            except UIA_TRANSIENT_ERRORS:
                continue

        for handle in list(handles):
            try:
                window = desktop.window(handle=handle)
                if not window.exists(timeout=1):
                    continue
                title = (window.window_text() or "").strip()
                print("Closing VS Code:", repr(title), "| Handle:", handle)
                try:
                    window.set_focus()
                except UIA_TRANSIENT_ERRORS:
                    pass
                try:
                    window.close()
                except UIA_TRANSIENT_ERRORS:
                    try:
                        import win32gui
                        import win32con

                        win32gui.PostMessage(handle, win32con.WM_CLOSE, 0, 0)
                    except Exception as error:
                        print("VS Code close warning:", error)
                        continue
                closed += 1
            except UIA_TRANSIENT_ERRORS as error:
                print("VS Code close skipped:", error)

        self.vscode_window_handle = None
        if closed:
            time.sleep(2.0)
        print(f"Closed {closed} VS Code window(s).")