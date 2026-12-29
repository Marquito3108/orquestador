"""Ejecuta un comando de shell con timeout que sí corta: mata el árbol completo, no solo el shell.

`subprocess.run(shell=True, timeout=…)` mata únicamente el shell. Si el comando lanzó hijos (npm → playwright →
chrome) siguen con los pipes abiertos y `communicate()` espera para siempre: el timeout no corta nada (visto en una
e2e de 22 min con tope de 900 s)."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

WIN = sys.platform == "win32"


def kill_tree(proc: subprocess.Popen) -> None:
    if WIN:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def run_shell(cmd: str, cwd: Path | None = None, env: dict | None = None, timeout: int = 900,
              stdin=subprocess.DEVNULL) -> tuple[int | None, str, str]:
    """Devuelve (código, stdout, stderr). El código es None si venció el timeout (ya se mató el árbol)."""
    extra = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WIN else {"start_new_session": True}
    proc = subprocess.Popen(cmd, shell=True, cwd=cwd, env=env, stdin=stdin, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", **extra)
    try:
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        try:
            out, err = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            out, err = "", ""
        return None, out or "", err or ""
