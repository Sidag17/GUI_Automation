from pywinauto import Desktop

from .app import StudioAppActions
from .binary_archive import archive_s37_binary
from .commander_gui import CommanderGuiActions
from .devices import DeviceActions
from .examples import ExampleActions
from .navigation import NavigationMixin
from .projects import ProjectActions
from .terminal import TerminalActions
from .vscode_ide import VSCodeIdeActions
from .waits import WaitMixin


class StudioAutomation(
    StudioAppActions,
    DeviceActions,
    ExampleActions,
    ProjectActions,
    TerminalActions,
    VSCodeIdeActions,
    CommanderGuiActions,
    NavigationMixin,
    WaitMixin,
):
    """Single shared Simplicity Studio UI automation session."""

    def __init__(self):
        self.desktop = Desktop(backend="uia")
        self.studio = None
        self.search_box = None
        self.cli_window_handle = None
        self.vscode_window_handle = None
        self.commander_window_handle = None
        self._last_s37_path = None
        self._last_project_dir = None

    def archive_build_s37(
        self,
        board,
        build_folder,
        application=None,
        project_hint=None,
    ):
        """
        Copy the verified .s37 into:

          <binary_path>/<board>/<gcc|llvm>/<application>/*.s37
        """
        return archive_s37_binary(
            board=board,
            build_folder=build_folder,
            application=application,
            project_hint=project_hint,
            s37_path=getattr(self, "_last_s37_path", None),
            project_dir=getattr(self, "_last_project_dir", None),
        )