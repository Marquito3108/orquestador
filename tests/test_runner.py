"""El tope de un agente deja el log y corta también a los procesos que lanzó."""
import sys
import time
from pathlib import Path

import pytest

from orquestador import paths
from orquestador.errors import OrqError
from orquestador.permissions import ToolGrant
from orquestador.runner import AgentCall, ClaudeRunner


def _call(cwd: Path, timeout_s: int = 1) -> AgentCall:
    return AgentCall(role="tester", prompt="hazlo", system="sistema", cwd=cwd, grant=ToolGrant(),
                     model="sonnet", schema={}, timeout_s=timeout_s, task_id="TR")


def test_timeout_writes_the_partial_log(tmp_path, monkeypatch):
    script = tmp_path / "hang.py"
    script.write_text("import time\nprint('parcial', flush=True)\ntime.sleep(30)\n", encoding="utf-8")
    runner = ClaudeRunner(sys.executable)
    monkeypatch.setattr(runner, "argv", lambda call, system_file: [sys.executable, str(script)])
    with pytest.raises(OrqError, match="superó 1s"):
        runner.run(_call(tmp_path))
    log = (paths.logs_dir() / "TR-tester.log").read_text(encoding="utf-8")
    assert "parcial" in log and "timeout 1s" in log


def test_timeout_stops_the_child_process(tmp_path, monkeypatch):
    marker = tmp_path / "siguio.txt"
    child = tmp_path / "child.py"
    child.write_text(
        "import time\nfrom pathlib import Path\ntime.sleep(3)\n"
        f"Path(r'{marker}').write_text('vivo', encoding='utf-8')\n",
        encoding="utf-8")
    parent = tmp_path / "parent.py"
    parent.write_text(
        "import subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, r'{child}'])\n"
        "time.sleep(30)\n",
        encoding="utf-8")
    runner = ClaudeRunner(sys.executable)
    monkeypatch.setattr(runner, "argv", lambda call, system_file: [sys.executable, str(parent)])
    with pytest.raises(OrqError, match="superó"):
        runner.run(_call(tmp_path))
    time.sleep(4)
    assert not marker.exists()
