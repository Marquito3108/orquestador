import sys
import time

from orquestador.shell import run_shell


def test_timeout_kills_grandchildren_holding_pipes():
    # el shell lanza un hijo que duerme y conserva stdout; con subprocess.run esto no volvía nunca
    cmd = f'"{sys.executable}" -c "import subprocess,sys,time; subprocess.Popen([sys.executable,\'-c\',\'import time; time.sleep(60)\']); time.sleep(60)"'
    t0 = time.time()
    code, _, _ = run_shell(cmd, timeout=2)
    assert code is None
    assert time.time() - t0 < 20


def test_returns_code_and_output():
    code, out, err = run_shell(f'"{sys.executable}" -c "print(42)"', timeout=30)
    assert code == 0 and out.strip() == "42"
