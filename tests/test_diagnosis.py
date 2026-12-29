import pytest
from pathlib import Path
from unittest.mock import patch, MagicMock

from orquestador.profile import ProjectProfile, Component, Commands
from orquestador.test_diagnosis import (
    identify_test_runner,
    parse_pytest_failures,
    parse_vitest_failures,
    parse_playwright_failures,
    diagnose_test_failures,
)


def test_identify_test_runner():
    assert identify_test_runner("pytest -v", "some log") == "pytest"
    assert identify_test_runner("python -m pytest", "some log") == "pytest"
    assert identify_test_runner("npm run test", "=== FAILURES ===\nFAILED test_x.py") == "pytest"

    assert identify_test_runner("vitest run", "some log") == "vitest"
    assert identify_test_runner("npm run test", "vitest version 1.0.0") == "vitest"

    assert identify_test_runner("playwright test", "some log") == "playwright"
    assert identify_test_runner("pnpm exec playwright test", "some log") == "playwright"
    assert identify_test_runner("npm run test", "running playwright e2e tests") == "playwright"

    assert identify_test_runner("npm run lint", "some lint output") == "unknown"


def test_parse_pytest_failures():
    tail = """
============================= FAILURES =============================
__________________________ test_defaults_full __________________________

    def test_defaults_full():
>       assert 1 == 2
E       AssertionError: assert 1 == 2

tests/test_permissions.py:123: AssertionError
========================= 1 failed in 0.12s =========================
FAILED tests/test_permissions.py::test_defaults_full - AssertionError: assert 1 == 2
FAILED tests/test_modes.py::test_modes[bad-profile] - OrqError: bad profile
"""
    failures = parse_pytest_failures(tail)
    assert len(failures) == 2

    # Check first failure (with line association from traceback)
    f1 = next(f for f in failures if f["test_name"] == "test_defaults_full")
    assert f1["file"] == "tests/test_permissions.py"
    assert f1["line"] == 123
    assert f1["assertion"] == "AssertionError: assert 1 == 2"

    # Check second failure
    f2 = next(f for f in failures if f["test_name"] == "test_modes[bad-profile]")
    assert f2["file"] == "tests/test_modes.py"
    assert f2["line"] is None
    assert f2["assertion"] == "OrqError: bad profile"


def test_parse_vitest_failures():
    tail = """
❯ tests/math.test.ts > basic addition > should add two numbers
  → AssertionError: expected 3 to be 4
    at tests/math.test.ts:45:10

 ❯ tests/foo.test.ts > suite > failing test
   → Error: some error
     at tests/foo.test.ts:12:34
"""
    failures = parse_vitest_failures(tail)
    assert len(failures) == 2

    f1 = next(f for f in failures if "math" in f["file"])
    assert f1["file"] == "tests/math.test.ts"
    assert f1["line"] == 45
    assert f1["test_name"] == "basic addition > should add two numbers"
    assert f1["assertion"] == "AssertionError: expected 3 to be 4"

    f2 = next(f for f in failures if "foo" in f["file"])
    assert f2["file"] == "tests/foo.test.ts"
    assert f2["line"] == 12
    assert f2["test_name"] == "suite > failing test"
    assert f2["assertion"] == "Error: some error"


def test_parse_playwright_failures():
    tail = """
  1) [chromium] › tests/example.spec.ts:10:3 › basic test ─────────────────────

    Error: page.goto: Navigation failed

       9 | test('basic test', async ({ page }) => {
    > 10 |   await page.goto('https://non-existent-url.local');
         |              ^
      11 | });

    at tests/example.spec.ts:10:14

  2) tests/auth.spec.ts:45:2 › login should succeed

    AssertionError: expected login button to be visible
"""
    failures = parse_playwright_failures(tail)
    assert len(failures) == 2

    f1 = next(f for f in failures if "example" in f["file"])
    assert f1["file"] == "tests/example.spec.ts"
    assert f1["line"] == 10
    assert f1["test_name"] == "basic test"
    assert "Navigation failed" in f1["assertion"]

    f2 = next(f for f in failures if "auth" in f["file"])
    assert f2["file"] == "tests/auth.spec.ts"
    assert f2["line"] == 45
    assert f2["test_name"] == "login should succeed"
    assert "AssertionError" in f2["assertion"]


@pytest.mark.parametrize(("exit_code", "isolated"), [(1, "same"), (1, "different"), (4, "same"), (-1, "same")])
def test_diagnose_requires_the_same_assertion(tmp_path, exit_code, isolated):
    profile = ProjectProfile(
        name="demo", slug="demo", root=str(tmp_path), architecture="monolito",
        components=[Component(name="app", path=".", kind="backend", commands=Commands(test="pytest"))]
    )

    # Create dummy test file so validator thinks it exists
    test_file = tmp_path / "tests" / "test_dummy.py"
    test_file.parent.mkdir(parents=True, exist_ok=True)
    test_file.touch()

    checks = [{
        "component": "app",
        "kind": "test",
        "cmd": "pytest",
        "ok": False,
        "code": 1,
        "tail": "tests/test_dummy.py:7: AssertionError\nFAILED tests/test_dummy.py::test_one - AssertionError: 1 != 2"
    }]

    with patch("subprocess.run") as mock_run:
        mock_proc = MagicMock()
        mock_proc.returncode = exit_code
        mock_proc.stdout = checks[0]["tail"] if isolated == "same" else checks[0]["tail"].replace("1 != 2", "1 != 3")
        mock_proc.stderr = ""
        mock_run.return_value = mock_proc

        diagnoses = diagnose_test_failures(profile, tmp_path, checks)

        assert len(diagnoses) == 1
        diag = diagnoses[0]
        confirmed = exit_code == 1 and isolated == "same"
        assert diag["status"] == ("reproduced" if confirmed else "pause")
        assert diag["runner"] == "pytest"
        assert len(diag["failures"]) == 1
        assert diag["failures"][0]["reproduced"] is confirmed
        assert diag["failures"][0]["line"] == 7


def test_diagnose_test_failures_unknown_runner_does_not_pause(tmp_path):
    profile = ProjectProfile(
        name="demo", slug="demo", root=str(tmp_path), architecture="monolito",
        components=[Component(name="app", path=".", kind="backend", commands=Commands(test="some-obscure-runner"))]
    )

    checks = [{
        "component": "app",
        "kind": "test",
        "cmd": "some-obscure-runner",
        "ok": False,
        "code": 1,
        "tail": "some obscure error log"
    }]

    diagnoses = diagnose_test_failures(profile, tmp_path, checks)

    assert len(diagnoses) == 1
    assert diagnoses[0]["status"] == "unknown"
    assert diagnoses[0]["runner"] == "unknown"


def test_identify_and_parse_angular_vitest_output(tmp_path):
    tail = """
⎯⎯⎯⎯⎯⎯⎯ Failed Tests 2 ⎯⎯⎯⎯⎯⎯⎯

 FAIL  |web-app| src/app/features/panel/panel.page.spec.ts > PanelPage > muestra enlaces esperados
AssertionError: expected 2 to be greater than or equal to 5
 ❯ src/app/features/panel/panel.page.spec.ts:57:55
     57|     expect(el.querySelectorAll('.acciones a').length).toBeGreaterThanOrEqual(5);

⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯[1/2]⎯

 FAIL  |web-app| src/app/features/timer/clock.page.spec.ts > ClockPage > el reloj baja con el paso del tiempo
Error: Test timed out in 5000ms.
 ❯ src/app/features/timer/clock.page.spec.ts:90:3

⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯[2/2]⎯
"""
    assert identify_test_runner("npm test -- --watch=false", tail) == "angular"
    failures = parse_vitest_failures(tail)
    assert len(failures) == 2
    assert failures[0]["file"] == "src/app/features/panel/panel.page.spec.ts"
    assert failures[0]["line"] == 57
    assert failures[0]["test_name"] == "PanelPage > muestra enlaces esperados"
    assert "AssertionError" in failures[0]["assertion"]
    assert failures[1]["file"] == "src/app/features/timer/clock.page.spec.ts"
    assert failures[1]["line"] == 90
    assert "Test timed out" in failures[1]["assertion"]


def test_diagnose_angular_runs_ng_test_include_not_vitest(tmp_path):
    profile = ProjectProfile(
        name="demo", slug="demo", root=str(tmp_path), architecture="monolito",
        components=[Component(name="web", path=".", kind="frontend", commands=Commands(test="npm test -- --watch=false"))]
    )
    spec = tmp_path / "src" / "app" / "routes.spec.ts"
    spec.parent.mkdir(parents=True, exist_ok=True)
    spec.touch()
    ng_cli = tmp_path / "node_modules" / "@angular" / "cli" / "bin" / "ng.js"
    ng_cli.parent.mkdir(parents=True, exist_ok=True)
    ng_cli.touch()

    tail = (
        " FAIL  |web-app| src/app/routes.spec.ts > rutas > titulo inicial\n"
        "AssertionError: expected 'A' to be 'B'\n"
        " ❯ src/app/routes.spec.ts:311:44\n"
    )
    checks = [{"component": "web", "kind": "test", "cmd": "npm test -- --watch=false", "ok": False, "code": 1, "tail": tail}]

    with patch("shutil.which", return_value="node"), patch("subprocess.run") as mock_run:
        mock_proc = MagicMock()
        mock_proc.returncode = 1
        mock_proc.stdout = tail
        mock_proc.stderr = ""
        mock_run.return_value = mock_proc

        diagnoses = diagnose_test_failures(profile, tmp_path, checks)

    assert len(diagnoses) == 1
    assert diagnoses[0]["runner"] == "angular"
    assert diagnoses[0]["status"] == "reproduced"
    called_args = mock_run.call_args[0][0]
    assert str(ng_cli) in called_args
    assert "test" in called_args and "--watch=false" in called_args
    assert "--include" in called_args and "src/app/routes.spec.ts" in called_args
    assert not any("vitest" in str(a) for a in called_args)


def test_diagnose_test_failures_pause_due_to_no_failures_identified(tmp_path):
    profile = ProjectProfile(
        name="demo", slug="demo", root=str(tmp_path), architecture="monolito",
        components=[Component(name="app", path=".", kind="backend", commands=Commands(test="pytest"))]
    )

    checks = [{
        "component": "app",
        "kind": "test",
        "cmd": "pytest",
        "ok": False,
        "code": 1,
        "tail": "SyntaxError: invalid syntax in config.py"
    }]

    diagnoses = diagnose_test_failures(profile, tmp_path, checks)

    assert len(diagnoses) == 1
    assert diagnoses[0]["status"] == "pause"
    assert diagnoses[0]["failures"] == []
    assert "No individual test files" in diagnoses[0]["message"]


def test_pause_keeps_the_tail_of_the_command_output(tmp_path):
    profile = ProjectProfile(
        name="demo", slug="demo", root=str(tmp_path), architecture="monolito",
        components=[Component(name="app", path=".", kind="backend", commands=Commands(test="pytest"))]
    )
    log = "\n".join(f"ruido {i}" for i in range(100)) + "\n\nerror TS2304: Cannot find name 'Foo'.\n"
    diagnoses = diagnose_test_failures(profile, tmp_path, [
        {"component": "app", "kind": "test", "cmd": "pytest", "ok": False, "code": 1, "tail": log}])
    tail = diagnoses[0]["tail"]
    assert tail.endswith("error TS2304: Cannot find name 'Foo'.")
    assert "ruido 99" in tail and "ruido 10" not in tail and len(tail.splitlines()) == 40


def test_diagnose_test_failures_pause_due_to_non_reproducible(tmp_path):
    profile = ProjectProfile(
        name="demo", slug="demo", root=str(tmp_path), architecture="monolito",
        components=[Component(name="app", path=".", kind="backend", commands=Commands(test="pytest"))]
    )

    # Create dummy test file
    test_file = tmp_path / "tests" / "test_dummy.py"
    test_file.parent.mkdir(parents=True, exist_ok=True)
    test_file.touch()

    checks = [{
        "component": "app",
        "kind": "test",
        "cmd": "pytest",
        "ok": False,
        "code": 1,
        "tail": "FAILED tests/test_dummy.py::test_one - AssertionError: 1 != 2"
    }]

    # Mock subprocess.run inside isolation runner to succeed (meaning failure didn't reproduce in isolation)
    with patch("subprocess.run") as mock_run:
        mock_proc = MagicMock()
        mock_proc.returncode = 0  # zero means test passed in isolation (non-reproducible)
        mock_proc.stdout = "PASSED tests/test_dummy.py::test_one"
        mock_proc.stderr = ""
        mock_run.return_value = mock_proc

        diagnoses = diagnose_test_failures(profile, tmp_path, checks)

        assert len(diagnoses) == 1
        assert diagnoses[0]["status"] == "pause"
        assert diagnoses[0]["failures"][0]["reproduced"] is False
        assert "Could not reproduce all failures" in diagnoses[0]["message"]
