"""Ejecución de agentes. El grafo solo conoce `Runner.run(call) -> dict`; el motor concreto sale del perfil."""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from . import paths
from .errors import AgentTimeout, ConfigError, OrqError
from .permissions import ToolGrant
from .profile import ProjectProfile

FORBIDDEN_FLAGS = ("--dangerously-skip-permissions", "--allow-dangerously-skip-permissions")


@dataclass
class AgentCall:
    role: str  # explorer | planner | ux | implementer | tester | e2e | devops | reviewer | security | visual | po
    prompt: str
    system: str
    cwd: Path
    grant: ToolGrant
    model: str
    schema: dict
    timeout_s: int = 1200
    task_id: str = ""


@dataclass
class AgentResult:
    output: dict
    cost_usd: float = 0.0
    raw: str = ""


class Runner(Protocol):
    def run(self, call: AgentCall) -> AgentResult: ...


class ClaudeRunner:
    def __init__(self, executable: str = ""):
        exe = executable or shutil.which("claude")
        if not exe:
            raise ConfigError("no se encontró `claude` en el PATH; instálalo o define models.runner_path en el perfil")
        self.exe = exe

    def argv(self, call: AgentCall, system_file: Path) -> list[str]:
        # Aislado de la configuración personal: sin hooks, MCP, skills ni CLAUDE.md del usuario; solo los del proyecto.
        argv = [self.exe, "-p", "--model", call.model, "--output-format", "json",
                "--permission-mode", "dontAsk", "--setting-sources", "project", "--strict-mcp-config",
                "--disable-slash-commands", "--append-system-prompt-file", str(system_file),
                "--json-schema", json.dumps(call.schema, ensure_ascii=False)]
        argv += ["--tools", ",".join(call.grant.tools)]
        if call.grant.allowed:
            argv += ["--allowedTools", ",".join(call.grant.allowed)]
        if call.grant.disallowed:
            argv += ["--disallowedTools", ",".join(call.grant.disallowed)]
        for d in call.grant.dirs:
            argv += ["--add-dir", d]
        assert not any(f in argv for f in FORBIDDEN_FLAGS)
        return argv

    def run(self, call: AgentCall) -> AgentResult:
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
            f.write(call.system)
            system_file = Path(f.name)
        try:
            proc = subprocess.Popen(self.argv(call, system_file), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, cwd=call.cwd.resolve(), text=True, encoding="utf-8",
                                    errors="replace", start_new_session=os.name != "nt")
            try:
                stdout, stderr = proc.communicate(call.prompt, timeout=call.timeout_s)
            except subprocess.TimeoutExpired:
                _stop_tree(proc)
                stdout, stderr = proc.communicate()
                _write_log(call, stdout, stderr, timed_out=True)
                # AgentTimeout (es un OrqError): el grafo le pide continuar sobre lo que ya escribió (ADR 0024)
                raise AgentTimeout(f"{call.role}: el agente superó {call.timeout_s}s") from None
            log = _write_log(call, stdout, stderr)
            if proc.returncode != 0:
                raise OrqError(f"{call.role}: claude terminó con código {proc.returncode} (ver {log})")
            return AgentResult(output=parse_output(stdout), cost_usd=_cost(stdout), raw=stdout)
        finally:
            system_file.unlink(missing_ok=True)


def _write_log(call: AgentCall, stdout: str | None, stderr: str | None, timed_out: bool = False) -> Path:
    log = paths.logs_dir() / f"{call.task_id or 'sin-tarea'}-{call.role}.log"
    text = (stdout or "") + "\n--- stderr ---\n" + (stderr or "")
    if timed_out:
        text += f"\n--- timeout {call.timeout_s}s ---\n"
    log.write_text(text, encoding="utf-8")
    return log


def _stop_tree(proc: subprocess.Popen) -> None:
    """Corta al agente y a los procesos que lanzó (Maven, npm). Si no, la suite sigue después del tope."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, text=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            proc.kill()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _cost(stdout: str) -> float:
    try:
        return float(json.loads(stdout).get("total_cost_usd") or 0.0)
    except (json.JSONDecodeError, AttributeError, TypeError, ValueError):
        return 0.0


def parse_output(stdout: str) -> dict:
    """Salida estructurada de `claude -p --output-format json`: `structured_output`, o el JSON dentro de `result`."""
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as e:
        raise OrqError("salida del agente no es JSON") from e
    if isinstance(data, dict) and isinstance(data.get("structured_output"), dict):
        return data["structured_output"]
    text = data.get("result", "") if isinstance(data, dict) else ""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise OrqError("el agente no devolvió el JSON del esquema")
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError as e:
        raise OrqError("el JSON del agente es inválido") from e


Script = Callable[[AgentCall], dict] | dict


@dataclass
class FakeRunner:
    """Runner determinista para pruebas y ensayos (`models.runner = "fake"`): no llama a ningún modelo."""
    scripts: dict[str, Script] = field(default_factory=dict)
    calls: list[AgentCall] = field(default_factory=list)

    def run(self, call: AgentCall) -> AgentResult:
        self.calls.append(call)
        script = self.scripts.get(call.role)
        if isinstance(script, AgentResult):
            return script
        if callable(script):
            output = script(call)
            return output if isinstance(output, AgentResult) else AgentResult(output=output)
        if isinstance(script, dict):
            return AgentResult(output=script)
        return AgentResult(output=DEFAULTS[call.role](call))


def _fake_plan(call: AgentCall) -> dict:
    return {"summary": "Plan de ensayo (runner fake)", "steps": ["Crear ORQ_FAKE.md con el requerimiento"],
            "files": ["ORQ_FAKE.md"], "risk": "low", "questions": [], "assumptions": [], "followups": [],
            "adr": {"needed": False, "title": "", "context": "", "decision": "", "consequences": ""}}


def _fake_impl(call: AgentCall) -> dict:
    (call.cwd / "ORQ_FAKE.md").write_text("Cambio de ensayo generado por el runner fake.\n", encoding="utf-8")
    return {"summary": "Creado ORQ_FAKE.md", "files": ["ORQ_FAKE.md"]}


def _fake_review(call: AgentCall) -> dict:
    return {"approved": True, "summary": "Sin hallazgos (runner fake)", "findings": []}


def _fake_explore(call: AgentCall) -> dict:
    return {"summary": "Contexto de ensayo", "files": [], "notes": []}


def _fake_ux(call: AgentCall) -> dict:
    return {"verdict": "ok", "summary": ""}


def _fake_po(call: AgentCall) -> dict:
    return {"verdict": "vigente", "title": "", "detail": "", "reason": "sin objeción (runner fake)"}


def _fake_noop(call: AgentCall) -> dict:
    return {"summary": "sin cambios", "files": []}


DEFAULTS = {"explorer": _fake_explore, "planner": _fake_plan, "ux": _fake_ux, "po": _fake_po,
            "implementer": _fake_impl, "tester": _fake_noop, "e2e": _fake_noop, "devops": _fake_noop,
            "reviewer": _fake_review, "security": _fake_review, "visual": _fake_review}


def make_runner(profile: ProjectProfile) -> Runner:
    if profile.models.runner == "fake":
        return FakeRunner()
    return ClaudeRunner(profile.models.runner_path)
