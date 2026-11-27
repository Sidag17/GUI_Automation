import pytest

from studio_automation.automation import StudioAutomation
from studio_automation.binary_resolve import normalize_mode
from studio_automation.matrix import load_test_cases


def _enabled_cases_need_studio() -> bool:
    """True when any enabled case uses Mode A (full Studio/VS Code flow)."""
    try:
        cases = load_test_cases()
    except Exception:
        return True
    for case in cases:
        try:
            if normalize_mode(case) == "full":
                return True
        except Exception:
            return True
    return False


@pytest.fixture(scope="session")
def studio():

    print("")
    print("=" * 70)
    print("SIMPLICITY STUDIO TEST SESSION")
    print("=" * 70)

    automation = StudioAutomation()

    # Mode A needs Studio. Mode B (runtest_only only) skips Studio/VS Code.
    if _enabled_cases_need_studio():
        automation.ensure_studio_session()
    else:
        print(
            "All enabled cases are mode=runtest_only. "
            "Skipping Simplicity Studio launch."
        )

    yield automation

    print("")
    print("=" * 70)
    print("PYTEST SESSION COMPLETE")
    print("=" * 70)

    try:
        automation.close_cli_terminal()
    except Exception as error:
        print("Terminal cleanup warning:", error)


@pytest.fixture(autouse=True)
def recover_studio_between_cases(request):
    """Normalize Studio UI before Mode A GUI cases only."""
    if request.node.get_closest_marker("gui") is None:
        yield
        return

    case = None
    if hasattr(request.node, "callspec"):
        case = request.node.callspec.params.get("case")

    mode = "full"
    if isinstance(case, dict):
        try:
            mode = normalize_mode(case)
        except Exception:
            mode = "full"

    if mode == "runtest_only":
        # Mode B: never touch Studio / Home tabs.
        yield
        return

    studio = request.getfixturevalue("studio")
    if studio.studio is None:
        studio.ensure_studio_session()
    studio.prepare_for_test_case()
    yield
