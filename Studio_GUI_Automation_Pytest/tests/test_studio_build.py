import pytest

from studio_automation.binary_archive import resolve_build_folder_for_archive
from studio_automation.binary_resolve import (
    normalize_mode,
    resolve_binary_for_case,
)
from studio_automation.matrix import load_test_cases


TEST_CASES = load_test_cases()


def _is_vscode_target(target_ide):
    value = str(target_ide or "").strip().lower()
    return value.startswith("vs code") or value.startswith("vscode")


def _case_build_folder(case) -> str:
    """Mode A uses build_folder; Mode B may only have ubai.compiler."""
    ubai = case.get("ubai") if isinstance(case.get("ubai"), dict) else {}
    return resolve_build_folder_for_archive(
        build_folder=case.get("build_folder"),
        compiler=(ubai or {}).get("compiler") or case.get("compiler"),
    )


def _run_commander_validation(studio, case, binary_path, launch_from):
    build_folder = _case_build_folder(case)
    print(f"VCOM/archive build_folder: {build_folder}")
    studio.run_commander_flash_and_vcom_test(
        binary_path=binary_path,
        application=case["application"],
        adapter_ip=case.get("adapter_ip"),
        commander_options=case.get("commander_options"),
        board=case["board"],
        build_folder=build_folder,
        project_hint=case.get("project_hint"),
        use_ip=case.get("use_ip"),
        serialno=case.get("serialno"),
        launch_commander_from=launch_from,
    )


@pytest.mark.gui
@pytest.mark.parametrize(
    "case",
    TEST_CASES,
    ids=[case["name"] for case in TEST_CASES],
)
def test_create_build_and_verify_s37(studio, case):
    mode = normalize_mode(case)
    print("")
    print("=" * 70)
    print(f"TEST: {case['name']}")
    print(f"MODE: {mode}")
    print(f"BOARD: {case['board']}")
    print(f"APPLICATION: {case['application']}")
    print(f"BINARY_SOURCE: {case.get('binary_source')}")
    print(f"TARGET IDE: {case.get('target_ide', '')}")
    print(f"BUILD FOLDER: {case.get('build_folder', '')}")
    print(f"RUNTEST: {case.get('runTest', False)}")
    print(f"USE_IP: {case.get('use_ip', True)}")
    print(f"ADAPTER IP: {case.get('adapter_ip', '')}")
    print(f"SERIALNO: {case.get('serialno', '')}")
    print("=" * 70)

    # ------------------------------------------------------------------
    # MODE B: runTest only — no Studio / VS Code
    # ------------------------------------------------------------------
    if mode == "runtest_only":
        if not case.get("runTest"):
            raise AssertionError("mode=runtest_only requires runTest=true")

        binary_path = resolve_binary_for_case(case, build_binary=None)
        print("Mode B binary ready:", binary_path)

        try:
            _run_commander_validation(
                studio,
                case,
                binary_path=binary_path,
                launch_from="exe",
            )
            print("")
            print("=" * 70)
            print("TEST PASSED (Mode B runTest only)")
            print(f"Board: {case['board']}")
            print(f"Application: {case['application']}")
            print(f"Binary: {binary_path}")
            print("Commander flash + VCOM validation: PASSED")
            print("=" * 70)
        finally:
            try:
                studio.close_commander()
            except Exception as error:
                print("Commander cleanup warning:", error)
        return

    # ------------------------------------------------------------------
    # MODE A: Studio create + build (+ optional runTest)
    # ------------------------------------------------------------------
    print(f"Opening Devices page for board: {case['board']}")
    studio.open_devices()
    studio.open_add_device_search()
    studio.search_board(case["board"])
    studio.select_board(case["board"])
    print(f"Board selected successfully: {case['board']}")

    studio.open_example_projects_and_demos()

    ml_application_count = None
    if case.get("count_ml_apps", True):
        ml_application_count = studio.count_machine_learning_applications()
        print("")
        print("-" * 70)
        print(f"Board: {case['board']}")
        print("Machine Learning applications supported:", ml_application_count)
        print("-" * 70)

    studio.search_application(case["application"])
    studio.create_production_application(case["application"])
    studio.select_target_ide(case["target_ide"])
    studio.finish_project_creation()
    studio.open_project_in_target_ide(case["target_ide"])

    archived = None
    try:
        project_hint = case.get("project_hint") or "aiml_soc_blink"

        if _is_vscode_target(case["target_ide"]):
            print("Starting VS Code Silicon Labs build verification...")
            result = studio.run_vscode_si_build(
                project_hint=project_hint,
                build_timeout=900,
                build_folder=case["build_folder"],
            )
        else:
            print("Starting CMake build verification...")
            result = studio.run_cmake_workflow(
                build_folder=case["build_folder"]
            )

        assert result is True, (
            f"Build verification failed for application "
            f"'{case['application']}' on board '{case['board']}'."
        )

        archived = studio.archive_build_s37(
            board=case["board"],
            build_folder=case["build_folder"],
            application=case["application"],
            project_hint=project_hint,
        )

        if case.get("runTest"):
            binary_path = resolve_binary_for_case(
                case, build_binary=archived
            )
            # Keep VS Code open so Tools → Simplicity Commander is available.
            _run_commander_validation(
                studio,
                case,
                binary_path=binary_path,
                launch_from="vscode",
            )

        print("")
        print("=" * 70)
        print("TEST PASSED")
        print(f"Board: {case['board']}")
        print(f"Application: {case['application']}")
        if ml_application_count is not None:
            print(
                "Machine Learning applications supported:",
                ml_application_count,
            )
        print(".s37 binary verified successfully.")
        print(f"Archived .s37: {archived}")
        if case.get("runTest"):
            print("Commander flash + VCOM validation: PASSED")
        print("=" * 70)

    finally:
        # Close Commander first, then VS Code, so the next case reopens both.
        try:
            studio.close_commander()
        except Exception as error:
            print("Commander cleanup warning:", error)

        if _is_vscode_target(case.get("target_ide")):
            try:
                studio.close_vscode()
            except Exception as error:
                print("VS Code cleanup warning:", error)
        else:
            try:
                studio.close_cli_terminal()
            except Exception as error:
                print("Terminal cleanup warning:", error)
