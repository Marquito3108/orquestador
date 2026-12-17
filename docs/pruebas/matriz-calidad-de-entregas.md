# Matriz: fallas de entrega y lo que el orquestador hace para evitarlas

Alcance: cualquier proyecto. Cada fila es un tipo de falla que se ve al evaluar entregas hechas con agentes, el cambio
del orquestador que la previene y la prueba que lo cubre. Nada depende del stack ni de un proyecto concreto: los
prefijos de ids, el idioma, los tamaños de pantalla y los comandos salen del perfil de cada proyecto.

Automatizadas: `tests/test_trace_and_quality.py`, `tests/test_init_generic.py` y `tests/test_agent_design.py` (runner
fake, git real). ADR 0019, 0020 y 0021.

| Falla | Causa en el orquestador | Cambio | Prueba |
|---|---|---|---|
| Faltan partes de la spec | El plan no declaraba qué ids cubría | `traces` en el plan; huecos → una vuelta del planificador → gate o backlog; veredicto por id; `missing` es major | `test_t02`–`test_t05`, `test_t17`, `test_t18` |
| Convención de ids distinta por proyecto | Prefijos fijos | Prefijos por proyecto detectados del corpus; sin prefijos no se traza; claves de Jira excluidas | `test_t01b`–`test_t01d`, `test_g01`, `test_g02` |
| Pruebas que citan otro criterio, o criterios sin prueba | Nadie lo comprobaba | Criterios exigen `test`/`e2e`; check `trace` de ids citados | `test_t07`, `test_t08` |
| E2e que no prueban el sistema real | Se podía simular la API propia | `e2e` bloqueante; regla «backend real» solo si hay backend | `test_t10`, `test_t22`, `test_t23` |
| Dependencias vulnerables | Sin auditoría | `audit` por ecosistema, consultivo o bloqueante | `test_t09`, `test_t11`, `test_t15`, `test_g06` |
| Errores internos ante entradas inválidas | Sin reglas para backend | Validación y error de cliente del protocolo, solo si hay backend | `test_t22`, `test_t23` |
| Interfaz rota en tamaños soportados, sin accesibilidad o con idiomas mezclados | Nadie lo miraba | Reglas de tamaños, accesibilidad e idioma, solo si hay interfaz y con valores del perfil | `test_t22`, `test_t23`, `test_g03`, `test_g04` |
| Servicios implícitos y suites que no terminan | No había paso previo | `setup` (sugerido desde docker compose); aviso de suite que no termina | `test_t12`–`test_t14`, `test_g05` |
| «Hecho» sin respaldo | El cierre lo decía el agente | Evidencia [V]/[S]; contrato `verified`/`blocked` | `test_t19`–`test_t21`, `test_d01`–`test_d04` |
| Reintentos que repiten el mismo error | Sin corte | Huella del fallo: se corta a la segunda vez | `test_d05`–`test_d08` |
| El mismo error en la siguiente tarea | Sin memoria | Lecciones por proyecto | `test_d09`–`test_d11` |
