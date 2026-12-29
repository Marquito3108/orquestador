"""Deterministic test failure diagnosis module.

Parses test runner outputs (pytest, Vitest, Angular, Playwright), extracts failures (file, line, assertion),
and runs them in isolation (without shell interpolation) to determine if they are reproducible.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .profile import ProjectProfile

_ANGULAR_FAIL_RE = re.compile(r"(?m)^\s*FAIL\s+\|[^|\r\n]+\|\s+\S+\.(?:test|spec)\.[cm]?[jt]sx?\s*>")
_VITEST_FAIL_RE = re.compile(r"(?m)^\s*FAIL\s+\S+\.(?:test|spec)\.[cm]?[jt]sx?\s*>")


def _package_uses_ng_test(cwd: Path | None) -> bool:
    if cwd is None:
        return False
    pkg = cwd / "package.json"
    if not pkg.is_file():
        return False
    try:
        scripts = json.loads(pkg.read_text(encoding="utf-8", errors="ignore")).get("scripts") or {}
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(scripts, dict) and "ng test" in str(scripts.get("test", "")).lower()


def _cmd_has_token(cmd_lower: str, name: str) -> bool:
    return bool(re.search(rf"(?:^|[\s/\\\"']){re.escape(name)}(?:\.exe|\.cmd|\.bat)?(?=$|[\s\"'])", cmd_lower))


def identify_test_runner(cmd: str, tail: str, cwd: Path | None = None) -> str:
    """Identifies which test runner is being used based on command, output tail, and optional component directory."""
    cmd_lower = cmd.lower()
    tail_lower = tail.lower()

    if _cmd_has_token(cmd_lower, "pytest") or "pytest" in tail_lower or "=== failures ===" in tail_lower:
        return "pytest"
    if _cmd_has_token(cmd_lower, "playwright") or "playwright" in tail_lower or re.search(r"\[\w+\]\s+›.*\.spec\.", tail):
        return "playwright"
    if "ng test" in cmd_lower or _ANGULAR_FAIL_RE.search(tail):
        return "angular"
    if cwd is not None and (cwd / "angular.json").is_file() and _package_uses_ng_test(cwd) and "test" in cmd_lower:
        return "angular"
    if _cmd_has_token(cmd_lower, "vitest") or "vitest" in tail_lower or _VITEST_FAIL_RE.search(tail) or ("❯" in tail_lower and "serialize" in tail_lower):
        return "vitest"

    return "unknown"


def parse_pytest_failures(tail: str) -> list[dict]:
    """Parses pytest output to extract failing tests with file, line, and assertion details."""
    failures = []
    lines = tail.splitlines()

    # Step 1: Scan for "FAILED" summary lines
    for line in lines:
        line = line.strip()
        if line.startswith("FAILED "):
            # Example format: FAILED tests/test_modes.py::test_modes[bad-profile] - OrqError: ...
            rest = line[len("FAILED "):].strip()
            if "::" in rest:
                file_part, test_rest = rest.split("::", 1)
                if " - " in test_rest:
                    test_name, assertion = test_rest.split(" - ", 1)
                else:
                    test_name = test_rest
                    assertion = ""
                failures.append({
                    "file": file_part.strip().replace("\\", "/"),
                    "line": None,
                    "test_name": test_name.strip(),
                    "test_id": f"{file_part.strip()}::{test_name.strip()}",
                    "assertion": assertion.strip()
                })

    # Step 2: Scan for line numbers and traceback details
    for line in lines:
        line = line.strip()
        # Matches: "tests/test_permissions.py:123: OrqError" or similar
        match = re.search(r"(?P<file>[a-zA-Z0-9_\-/\\\.]+\.py):(?P<line>\d+):(?P<assertion>.*)", line)
        if match:
            file_path = match.group("file").replace("\\", "/")
            line_num = int(match.group("line"))
            assertion = match.group("assertion").strip()

            # Try to associate this with an existing parsed failure under the same file
            associated = False
            for f in failures:
                if f["file"] in file_path or file_path in f["file"]:
                    if f["line"] is None:
                        f["line"] = line_num
                    if not f["assertion"] and assertion:
                        f["assertion"] = assertion
                    associated = True

            # If not associated with any FAILED line, but definitely a test file path, add as fallback
            if not associated and ("test_" in file_path or "conftest" in file_path):
                failures.append({
                    "file": file_path,
                    "line": line_num,
                    "test_name": "",
                    "test_id": file_path,
                    "assertion": assertion
                })

    return failures


def parse_vitest_failures(tail: str) -> list[dict]:
    """Parses Vitest and Angular unit-test (Vitest) output to extract failing tests."""
    failures = []
    lines = tail.splitlines()
    headers = list(re.finditer(
        r"(?m)^\s*FAIL\s+(?:\|[^|\r\n]+\|\s+)?(.+?\.(?:test|spec)\.[cm]?[jt]sx?)\s*>\s*(.+)$", tail
    ))
    for i, header in enumerate(headers):
        file, name = header.groups()
        file = file.strip().replace("\\", "/")
        block = tail[header.end():headers[i + 1].start() if i + 1 < len(headers) else len(tail)]
        at = re.search(re.escape(file) + r":(\d+):\d+", block.replace("\\", "/"))
        assertion = re.search(r"(?m)^\s*((?:AssertionError|TypeError|RangeError|ReferenceError|Error):.*)$", block)
        failures.append({"file": file, "line": int(at[1]) if at else None,
                         "test_name": name.strip(), "test_id": name.strip(),
                         "assertion": assertion[1].strip() if assertion else ""})
    if failures:
        return failures

    for i, line in enumerate(lines):
        line = line.strip()

        # Matches: "❯ tests/foo.test.ts > test_name" (or with optional "|project|" prefix)
        if "❯" in line and ((".test." in line or ".spec." in line) or (">" in line)):
            parts = [p.strip() for p in line.split("❯")[1].split(">")]
            if len(parts) >= 1:
                potential_file = re.sub(r"^\|[^|]+\|\s*", "", parts[0])
                if any(ext in potential_file for ext in [".ts", ".js", ".tsx", ".jsx"]):
                    current_file = potential_file.replace("\\", "/")
                    current_test = " > ".join(parts[1:]) if len(parts) > 1 else ""

                    assertion = ""
                    line_num = None
                    # Look ahead for assertions and stack trace
                    for j in range(i + 1, min(i + 15, len(lines))):
                        next_line = lines[j].strip()
                        if "→" in next_line:
                            assertion = next_line.replace("→", "").strip()
                        elif ":" in next_line and any(ext in next_line for ext in [".ts", ".js", ".tsx", ".jsx"]):
                            match = re.search(r"(?P<file>[a-zA-Z0-9_\-/\\\.]+\.(?:ts|js|tsx|jsx)):(?P<line>\d+)", next_line)
                            if match:
                                line_num = int(match.group("line"))
                        # Stop lookahead if we see another test case starter
                        if "❯" in next_line:
                            break

                    failures.append({
                        "file": current_file,
                        "line": line_num,
                        "test_name": current_test,
                        "test_id": current_test,
                        "assertion": assertion
                    })

    # Fallback: simple line/file scanning
    if not failures:
        for line in lines:
            match = re.search(r"(?P<file>[a-zA-Z0-9_\-/\\\.]+\.(?:test|spec)\.(?:ts|js|tsx|jsx)):(?P<line>\d+)", line)
            if match:
                file_path = match.group("file").replace("\\", "/")
                line_num = int(match.group("line"))
                failures.append({
                    "file": file_path,
                    "line": line_num,
                    "test_name": "",
                    "test_id": file_path,
                    "assertion": "Vitest test failure"
                })

    return failures


def parse_playwright_failures(tail: str) -> list[dict]:
    """Parses Playwright output to extract failing tests."""
    failures = []
    lines = tail.splitlines()

    for i, line in enumerate(lines):
        line = line.strip()

        # Matches: "1) [chromium] › tests/foo.spec.ts:10:3 › test_name"
        # Or: "1) tests/foo.spec.ts:10:3 › test_name"
        match = re.search(r"^\d+\)\s+(?:\[(?P<project>[^\]]+)\]\s+›\s+)?"
                          r"(?P<file>.+?):(?P<line>\d+):\d+\s+›\s+(?P<test_name>.+)", line)
        if match:
            file_path = match.group("file").replace("\\", "/")
            selector_line = line_num = int(match.group("line"))
            test_name = match.group("test_name").strip().rstrip(" ─\t")

            assertion = ""
            # Look ahead for assertion/error details
            for j in range(i + 1, len(lines)):
                next_line = lines[j].strip()
                if re.match(r"^\d+\)", next_line) or "›" in next_line:
                    break
                if not assertion and (next_line.startswith("Error:") or "expect(" in next_line or "AssertionError" in next_line):
                    assertion = next_line
                at = re.search(re.escape(file_path) + r":(\d+):\d+", next_line.replace("\\", "/"))
                if at and assertion:
                    line_num = int(at[1])
                    break

            failures.append({
                "file": file_path,
                "line": line_num,
                "selector_line": selector_line,
                "project": match["project"],
                "test_name": test_name,
                "test_id": test_name,
                "assertion": assertion
            })

    # Fallback: simple line/file scanning
    if not failures:
        for line in lines:
            match = re.search(r"(?P<file>[a-zA-Z0-9_\-/\\\.]+\.spec\.(?:ts|js|tsx|jsx)):(?P<line>\d+):(?P<col>\d+)", line)
            if match:
                file_path = match.group("file").replace("\\", "/")
                line_num = int(match.group("line"))
                failures.append({
                    "file": file_path,
                    "line": line_num,
                    "test_name": "",
                    "test_id": file_path,
                    "assertion": "Playwright test failure"
                })

    return failures


def get_python_executable(workdir: Path, component_path: Path) -> str:
    """Locates the Python virtual environment executable if available, falling back to current Python interpreter."""
    # Option 1: local .venv in component
    p1 = workdir / component_path / ".venv" / "Scripts" / "python.exe"
    if p1.is_file():
        return str(p1)

    # Option 2: local .venv in workdir
    p2 = workdir / ".venv" / "Scripts" / "python.exe"
    if p2.is_file():
        return str(p2)

    for root in (workdir / component_path, workdir):
        executable = root / ".venv" / "bin" / "python"
        if executable.is_file():
            return str(executable)

    # Fallback to sys.executable
    return sys.executable


def run_isolation_command(workdir: Path, component_path: Path, runner: str, failure: dict) -> tuple[bool, int, str]:
    """Runs a single test in isolation using list-based arguments (no shell interpolation)."""
    cwd = workdir / component_path

    if runner == "pytest":
        executable = get_python_executable(workdir, component_path)
        # Isolation command: python -m pytest <file>::<test_name>
        if failure.get("test_name"):
            args = [executable, "-m", "pytest", f"{failure['file']}::{failure['test_name']}"]
        else:
            args = [executable, "-m", "pytest", failure["file"]]

    elif runner == "angular":
        node = shutil.which("node")
        cli = next((base / "node_modules" / "@angular" / "cli" / "bin" / "ng.js" for base in (cwd, workdir)
                    if (base / "node_modules" / "@angular" / "cli" / "bin" / "ng.js").is_file()), None)
        if node and cli is not None:
            prefix = [node, str(cli)]
        else:
            ng = shutil.which("ng")
            if not ng:
                return False, -2, "angular cli (ng) no está instalado en el checkout"
            prefix = [ng]
        args = [*prefix, "test", "--watch=false", "--include", failure["file"]]
        leaf = failure.get("test_name", "").split(" > ")[-1].strip()
        if leaf:
            args += ["--filter", re.escape(leaf)]

    elif runner in ("vitest", "playwright"):
        node = shutil.which("node")
        entry = "vitest/vitest.mjs" if runner == "vitest" else "@playwright/test/cli.js"
        cli = next((base / "node_modules" / entry for base in (cwd, workdir)
                    if (base / "node_modules" / entry).is_file()), None)
        if not node or cli is None:
            return False, -2, f"{runner} no está instalado en el checkout"
        prefix = [node, str(cli)]
        if runner == "vitest":
            name_pattern = r"\s+".join(re.escape(part) for part in failure["test_name"].split(" > "))
            args = [*prefix, "run", "--testNamePattern", f"^{name_pattern}$", "--", failure["file"]]
        else:  # playwright
            project = [f"--project={failure['project']}"] if failure.get("project") else []
            args = [*prefix, "test", "--reporter=list", "--retries=0", *project, "--",
                    f"{failure['file']}:{failure['selector_line']}"]
    else:
        return False, -1, "Unknown test runner"

    timeout = 90 if runner == "angular" else 45
    try:
        proc = subprocess.run(
            args,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False  # Crucial for security: prevents shell injection!
        )
        # Returns (ok, returncode, output)
        return proc.returncode == 0, proc.returncode, proc.stdout + proc.stderr
    except subprocess.TimeoutExpired as e:
        partial = ""
        for chunk in (e.stdout, e.stderr):
            if chunk:
                partial += chunk.decode("utf-8", "replace") if isinstance(chunk, bytes) else chunk
        return False, -1, f"{partial[-2000:]}\ntimeout ({timeout}s)"
    except OSError as e:
        return False, -2, f"Failed to execute test in isolation: {e}"


def _clean(text: str) -> str:
    return re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)


def _excerpt(text: str, lines: int = 40, chars: int = 3000) -> str:
    """Las últimas líneas con contenido de la salida del comando: lo que quien reanuda necesita para saber qué pasó."""
    kept = [line.rstrip() for line in text.splitlines() if line.strip()]
    return "\n".join(kept[-lines:])[-chars:]


def _assertion(failure: dict) -> bool:
    return bool(failure["line"] and failure["test_name"] and re.search(
        r"\b(?:AssertionError|assert\b|expect\()", failure["assertion"], re.I))


def _same_assertion(first: dict, second: dict) -> bool:
    def normalized(value: str) -> str:
        return " ".join(value.split())
    return (_assertion(first) and _assertion(second)
            and all(first.get(k) == second.get(k) for k in ("file", "line", "test_name", "project"))
            and normalized(first["assertion"]) == normalized(second["assertion"]))


def diagnose_test_failures(profile: ProjectProfile, workdir: Path, checks: list[dict]) -> list[dict]:
    """Diagnoses test failures by parsing logs and reproducing them in isolation.

    Only inspects failing, non-advisory checks.
    """
    diagnoses = []

    for check in checks:
        if check.get("ok") or check.get("advisory"):
            continue

        comp_name = check.get("component", "")
        kind = check.get("kind", "")
        cmd = check.get("cmd", "")
        tail = _clean(check.get("tail", ""))

        # Find matching component path
        component_path = Path(".")
        for comp in profile.components:
            if comp.name == comp_name:
                component_path = Path(comp.path)
                break

        # Identify test runner
        runner = identify_test_runner(cmd, tail, cwd=workdir / component_path)

        if runner == "unknown":
            diagnoses.append({
                "component": comp_name,
                "kind": kind,
                "cmd": cmd,
                "status": "unknown",
                "runner": "unknown",
                "failures": [],
                "message": f"Unrecognized test runner for check: {cmd!r}; continuing with normal retry.",
                "tail": _excerpt(tail),
            })
            continue

        # Parse failures
        parser = {"pytest": parse_pytest_failures, "vitest": parse_vitest_failures,
                  "angular": parse_vitest_failures, "playwright": parse_playwright_failures}[runner]
        failures = parser(tail)

        # Filter failures to make sure the file exists under the component
        valid_failures = []
        component_root = (workdir / component_path).resolve()
        for f in failures[:10]:
            rel_file = f["file"]
            abs_file_path = (component_root / rel_file).resolve()
            if (not Path(rel_file).is_absolute() and not rel_file.startswith("-")
                    and abs_file_path.is_relative_to(component_root) and abs_file_path.is_file()):
                valid_failures.append(f)

        if not valid_failures:
            diagnoses.append({
                "component": comp_name,
                "kind": kind,
                "cmd": cmd,
                "status": "pause",
                "runner": runner,
                "failures": [],
                "message": "No individual test files or failures could be identified (possible build/syntax error).",
                "tail": _excerpt(tail),
            })
            continue

        # Attempt reproduction in isolation for each valid failure
        reproduced_count = 0
        reproduction_results = []

        for f in valid_failures:
            ok, code, output = (run_isolation_command(workdir, component_path, runner, f)
                                if f["test_name"] and (runner != "playwright" or f["line"])
                                else (False, -2, "falta un selector de prueba individual"))

            reproduced = not ok and code == 1 and any(_same_assertion(f, other) for other in parser(_clean(output)))
            if reproduced:
                reproduced_count += 1

            reproduction_results.append({
                "file": f["file"],
                "line": f["line"],
                "test_name": f["test_name"],
                "test_id": f["test_id"],
                "assertion": f["assertion"],
                "reproduced": reproduced,
                "isolation_code": code,
                "isolation_output": output[-500:] if output else ""
            })

        # Classify diagnosis status: if all identified tests reproduced (failed in isolation), we have confirmed reproducible failure.
        # Otherwise, if any passed or did not run properly, classify as pause (potential flakiness or non-reproducibility).
        all_reproduced = reproduced_count == len(failures)
        status = "reproduced" if all_reproduced else "pause"

        diagnoses.append({
            "component": comp_name,
            "kind": kind,
            "cmd": cmd,
            "status": status,
            "runner": runner,
            "failures": reproduction_results,
            "message": (
                f"Successfully reproduced all {len(valid_failures)} failing tests in isolation."
                if all_reproduced else
                f"Could not reproduce all failures in isolation ({reproduced_count}/{len(valid_failures)} reproduced). Flagged as pause."
            )
        })

    return diagnoses
