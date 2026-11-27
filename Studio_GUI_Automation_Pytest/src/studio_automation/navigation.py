import time

from .configuration import BOARD_SEARCH_TIMEOUT, PAGE_LOAD_TIMEOUT
from .uia_helpers import (
    UIA_TRANSIENT_ERRORS,
    board_match_score,
    element_name,
    element_type,
    is_usable,
)


class NavigationMixin:
    def _require_studio(self):
        if self.studio is None:
            raise RuntimeError(
                "Studio is not ready. Run 'Wait For Main Screen' first."
            )

    def _devices_nav_is_ready(self, studio=None):
        """True when left-nav DEVICES is visible (Hyperlink or Text)."""
        target = studio if studio is not None else self.studio
        if target is None:
            return False

        try:
            window = target.wrapper_object()
        except UIA_TRANSIENT_ERRORS:
            return False

        for control_type in ("Hyperlink", "Text", "Button", "ListItem"):
            try:
                devices = target.child_window(
                    title="DEVICES",
                    control_type=control_type,
                )
                if devices.exists(timeout=0.3):
                    wrapper = devices.wrapper_object()
                    if is_usable(wrapper):
                        return True
            except UIA_TRANSIENT_ERRORS:
                continue

        try:
            for element in window.descendants():
                try:
                    if element_name(element).lower() != "devices":
                        continue
                    if not is_usable(element):
                        continue
                    return True
                except UIA_TRANSIENT_ERRORS:
                    continue
        except UIA_TRANSIENT_ERRORS:
            return False

        return False

    def _home_tab_is_open(self):
        """True if a top document tab named Home is present."""
        for tab in self._get_top_tabs():
            try:
                if element_name(tab).lower() == "home" and is_usable(tab):
                    return True
            except UIA_TRANSIENT_ERRORS:
                continue
        return False

    def _click_left_nav_home(self):
        """
        Click HOME in the left navigation bar.

        Used when the Home document tab is missing/closed, or when
        another tab (board / .slcp) is active and we must return Home.
        """
        self._require_studio()
        print("Clicking left-nav HOME...")

        window = self.studio.wrapper_object()
        candidates = []

        for element in window.descendants():
            try:
                name = element_name(element)
                if name.lower() != "home":
                    continue
                if not is_usable(element):
                    continue

                control_type = element_type(element)
                priority = {
                    "Hyperlink": 0,
                    "Button": 1,
                    "ListItem": 2,
                    "TreeItem": 3,
                    "Text": 4,
                    "Custom": 5,
                    "Group": 6,
                }
                # Prefer left-nav style labels; top tab is usually "Home"
                # under a tab Group — both are acceptable click targets.
                candidates.append(
                    (priority.get(control_type, 100), element, name, control_type)
                )
            except UIA_TRANSIENT_ERRORS:
                continue

        if not candidates:
            raise RuntimeError("Left-nav HOME control was not found.")

        candidates.sort(key=lambda item: item[0])
        _, target, name, control_type = candidates[0]

        print(
            "Selected HOME control:",
            repr(name),
            "| Type:",
            control_type,
        )

        self.studio.wrapper_object().set_focus()
        target.click_input()
        self.search_box = None
        print("Left-nav HOME clicked.")

    def _find_home_tab_text(self, window):
        """Locate the Home tab Text control under a Group parent."""
        for element in window.descendants(control_type="Text"):
            try:
                if element_name(element).lower() != "home":
                    continue
                if not element.is_visible():
                    continue
                parent = element.parent()
                if element_type(parent) != "Group":
                    continue
                return element
            except UIA_TRANSIENT_ERRORS:
                continue
        return None

    def _tab_label_from_group(self, group):
        """Return the primary Text label inside a tab Group, if any."""
        try:
            for child in group.children():
                try:
                    if element_type(child) != "Text":
                        continue
                    name = element_name(child)
                    if name and is_usable(child):
                        return child
                except UIA_TRANSIENT_ERRORS:
                    continue

            for text in group.descendants(control_type="Text"):
                try:
                    name = element_name(text)
                    if name and is_usable(text):
                        return text
                except UIA_TRANSIENT_ERRORS:
                    continue
        except UIA_TRANSIENT_ERRORS:
            return None
        return None

    def _get_top_tabs(self):
        """Discover top document tabs via UIA tree structure."""
        window = self.studio.wrapper_object()
        home_tab = self._find_home_tab_text(window)

        if home_tab is None:
            return []

        try:
            home_group = home_tab.parent()
            tab_row = home_group.parent()
        except UIA_TRANSIENT_ERRORS:
            return [home_tab]

        tabs = []
        seen_handles = set()

        try:
            siblings = tab_row.children()
        except UIA_TRANSIENT_ERRORS:
            return [home_tab]

        for sibling in siblings:
            try:
                if element_type(sibling) != "Group":
                    continue

                label = self._tab_label_from_group(sibling)
                if label is None:
                    continue

                handle = getattr(label, "handle", None)
                if handle is not None:
                    if handle in seen_handles:
                        continue
                    seen_handles.add(handle)

                tabs.append(label)
            except UIA_TRANSIENT_ERRORS:
                continue

        if not tabs:
            return [home_tab]

        try:
            tabs.sort(key=lambda item: item.rectangle().left)
        except UIA_TRANSIENT_ERRORS:
            pass

        return tabs

    def _tab_exists(self, tab_name):
        for tab in self._get_top_tabs():
            try:
                if element_name(tab) == tab_name:
                    return True
            except UIA_TRANSIENT_ERRORS:
                continue
        return False

    def _wait_for_tab_to_close(self, tab_name, timeout=10):
        start_time = time.time()
        while time.time() - start_time < timeout:
            if not self._tab_exists(tab_name):
                return True
            time.sleep(0.5)
        return False

    def _wait_for_search_box(self):
        print("Waiting for Devices search box...")
        start_time = time.time()

        while time.time() - start_time < PAGE_LOAD_TIMEOUT:
            try:
                window = self.studio.wrapper_object()
                edits = window.descendants(control_type="Edit")
                visible_edits = []

                for edit in edits:
                    try:
                        if not (edit.is_visible() and edit.is_enabled()):
                            continue

                        visible_edits.append(edit)
                        name = element_name(edit)
                        if "search" in name.lower():
                            print("Devices search box found.")
                            return edit
                    except UIA_TRANSIENT_ERRORS:
                        continue

                if len(visible_edits) == 1:
                    print(
                        "Single visible Edit detected. "
                        "Using it as Devices search box."
                    )
                    return visible_edits[0]

            except UIA_TRANSIENT_ERRORS:
                pass

            print("Devices page is still loading...")
            time.sleep(1)

        raise RuntimeError("Devices search box was not found.")

    def _activate_home_tab(self, timeout=30):
        """
        Make Home the active document tab.

        1) If Home tab is missing, open it via left-nav HOME.
        2) Click the Home top tab.
        3) Wait until DEVICES nav is usable (Home content ready).
        """
        self._require_studio()
        print("Ensuring Studio Home tab is active...")
        start_time = time.time()
        left_nav_clicked = False

        while time.time() - start_time < timeout:
            try:
                # If Home document tab is not open, open it from left nav.
                if not self._home_tab_is_open():
                    if not left_nav_clicked:
                        print(
                            "Home tab is not open. "
                            "Opening via left-nav HOME..."
                        )
                    try:
                        self._click_left_nav_home()
                        left_nav_clicked = True
                    except RuntimeError as error:
                        print("Left-nav HOME click warning:", error)

                    time.sleep(0.5)

                    # Left-nav HOME alone may already show Home content.
                    if self._devices_nav_is_ready():
                        # Prefer also having the Home tab selected when present.
                        if self._home_tab_is_open():
                            for tab in self._get_top_tabs():
                                try:
                                    if element_name(tab).lower() != "home":
                                        continue
                                    if not is_usable(tab):
                                        continue
                                    tab.click_input()
                                    break
                                except UIA_TRANSIENT_ERRORS:
                                    continue
                        print("Home is active (DEVICES ready).")
                        self.search_box = None
                        return

                    continue

                # Home tab exists — click it to activate.
                for tab in self._get_top_tabs():
                    try:
                        if element_name(tab).lower() != "home":
                            continue
                        if not is_usable(tab):
                            continue

                        print("Home tab found.")
                        self.studio.wrapper_object().set_focus()
                        tab.click_input()
                        print("Home tab clicked.")
                        self.search_box = None

                        if self._devices_nav_is_ready():
                            print("Home tab is active.")
                            return

                        print(
                            "Home clicked but DEVICES is "
                            "not ready yet..."
                        )
                    except UIA_TRANSIENT_ERRORS:
                        continue

                # Fallback: left-nav HOME even if a Home-named control exists
                # but top-tab click did not activate content.
                if not left_nav_clicked or True:
                    try:
                        self._click_left_nav_home()
                        left_nav_clicked = True
                        if self._devices_nav_is_ready():
                            print("Home is active after left-nav HOME.")
                            self.search_box = None
                            return
                    except RuntimeError as error:
                        print("Left-nav HOME fallback warning:", error)

            except UIA_TRANSIENT_ERRORS as error:
                print("Unable to activate Home:", error)

            time.sleep(0.5)

        raise RuntimeError(
            "Unable to activate Simplicity Studio Home tab."
        )

    def _collect_nearby_text(self, element):
        parts = []

        def _add(ctrl):
            try:
                name = element_name(ctrl)
                if name:
                    parts.append(name)
            except UIA_TRANSIENT_ERRORS:
                pass

        _add(element)
        try:
            parent = element.parent()
        except UIA_TRANSIENT_ERRORS:
            parent = None

        if parent is not None:
            _add(parent)
            try:
                for child in parent.children():
                    _add(child)
            except UIA_TRANSIENT_ERRORS:
                pass
            try:
                grand = parent.parent()
            except UIA_TRANSIENT_ERRORS:
                grand = None
            if grand is not None:
                try:
                    for child in grand.children():
                        _add(child)
                        try:
                            for grand_child in child.children():
                                _add(grand_child)
                        except UIA_TRANSIENT_ERRORS:
                            pass
                except UIA_TRANSIENT_ERRORS:
                    pass

        return " ".join(parts).lower()

    def _is_virtual_board_result(self, element):
        try:
            name = element_name(element).lower()
            control_type = element_type(element)
            nearby = self._collect_nearby_text(element)
        except UIA_TRANSIENT_ERRORS:
            return False

        # Reject Connected / USB explicitly (name may include "Connected").
        if "connected" in name or "usb:" in name:
            return False
        if "usb:" in nearby and "virtual" not in nearby:
            return False
        if control_type == "TreeItem":
            return False

        # Require Virtual, and reject if this row is clearly Connected.
        if "virtual" in name:
            return True
        if "virtual" in nearby and "connected" not in name:
            # Avoid parent-bleed: if nearby has both, require name not Connected.
            if "connected" in nearby and "virtual" in nearby:
                return "virtual" in name or name.endswith("virtual")
            return True
        return False

    def _wait_for_board_result(self, board_name):
        print(
            f"Waiting for VIRTUAL board result containing '{board_name}'..."
        )
        start_time = time.time()

        while time.time() - start_time < BOARD_SEARCH_TIMEOUT:
            try:
                window = self.studio.wrapper_object()
                ranked = []

                for element in window.descendants():
                    try:
                        name = element_name(element)
                        control_type = element_type(element)
                        score = board_match_score(name, board_name)

                        if score is None:
                            continue
                        if not element.is_visible():
                            continue
                        if control_type == "Edit":
                            continue
                        if not self._is_virtual_board_result(element):
                            continue

                        type_priority = {
                            "ListItem": 0,
                            "DataItem": 1,
                            "Hyperlink": 2,
                            "Button": 3,
                            "Custom": 4,
                            "Text": 5,
                            "TreeItem": 90,
                        }
                        ranked.append(
                            (
                                score,
                                type_priority.get(control_type, 100),
                                element,
                            )
                        )
                    except UIA_TRANSIENT_ERRORS:
                        continue

                if ranked:
                    ranked.sort(key=lambda item: (item[0], item[1]))
                    result = ranked[0][2]
                    print(
                        "Selected VIRTUAL board result:",
                        repr(element_name(result)),
                        "| Type:",
                        element_type(result),
                        "| Match score:",
                        ranked[0][0],
                    )
                    return result

            except UIA_TRANSIENT_ERRORS:
                pass

            print("Virtual board result not ready yet...")
            time.sleep(1)

        raise RuntimeError(
            f"No VIRTUAL result found for board '{board_name}'."
        )

    def prepare_for_test_case(self):
        """
        Normalize Studio UI before each matrix case.

        Order matters for multi-case runs:
        1) Ensure Home tab exists/active (left-nav HOME if needed)
        2) Close leftover board/project/.slcp tabs
        3) Activate Home again so the next case starts clean
        """
        self._require_studio()
        print("Preparing Studio workspace for next test case...")

        try:
            self.studio.wrapper_object().set_focus()
        except UIA_TRANSIENT_ERRORS as error:
            print("Could not focus Studio:", error)

        # Step 1: make sure Home exists (don't wait forever on other tabs).
        try:
            self._activate_home_tab(timeout=30)
        except RuntimeError as error:
            print("Home activation warning:", error)

        # Step 2: close board / project / .slcp tabs, keep Home.
        self.close_previous_tabs()

        # Step 3: Home must be active after closing others.
        try:
            self._activate_home_tab(timeout=20)
        except RuntimeError as error:
            print("Home re-activation warning:", error)

        self.search_box = None
        print("Studio workspace ready.")