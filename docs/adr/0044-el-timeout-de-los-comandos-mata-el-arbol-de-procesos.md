# 0044. El timeout de los comandos mata el árbol de procesos

- Estado: aceptado
- Fecha: 2026-12-28
- Origen: manual
- Enmienda a: 0043

## Contexto

En la primera tarea real con la pila automática (ADR 0043), el check `e2e` (`npm run e2e` → Playwright → Chrome) no
terminó en 43 minutos con `command_timeout_s = 900`. `subprocess.run(shell=True, timeout=…)` mata solo el shell; los
nietos conservan los pipes abiertos y `communicate()` espera sin fin. El tope no cortaba nada en Windows, y la tarea
quedaba colgada con la pila ocupando los puertos.

## Decisión

- `shell.run_shell` ejecuta el comando en su propio grupo de procesos (`CREATE_NEW_PROCESS_GROUP` en Windows, sesión
  nueva en POSIX) y, al vencer el timeout, mata el árbol completo (`taskkill /T /F` o `killpg`).
- `workspace._run` (setup, capture y checks) y `stack._sh` (prepare, after_up) lo usan. El mensaje de timeout no cambia.

## Consecuencias

- Un check colgado falla a los `command_timeout_s` y la tarea sigue su flujo de reintentos, con la pila bajando por
  `stop = after_checks`.
- Las pruebas de `tests/test_shell.py` cubren el caso del hijo que retiene los pipes.
