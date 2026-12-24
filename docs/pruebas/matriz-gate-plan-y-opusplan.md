# Matriz de pruebas: opusplan y decisiones sobre el plan

Alcance: modelos `opusplan` (Opus planea; Sonnet implementa y revisa), las cuatro decisiones del GATE-PLAN
(`approve`, `reject`, `revise`, `edit`) y los planes escritos desde el chat (`task new --plan-file`).

Automatizadas: `tests/test_plan_gate.py` (runner fake, git real). Reales: con Claude CLI sobre un proyecto temporal.

## Modelos

| ID | Escenario | Esperado | Prueba |
|---|---|---|---|
| M01 | `init --yes` | Preset `opusplan`: planificador `opus`, implementador y revisor `sonnet` | `test_m01_init_defaults_to_opusplan` |
| M02 | Init eligiendo `opus`, `sonnet` o `personalizado` | Cada rol queda con su modelo; `show` dice el preset | `test_m02_init_model_presets` |
| M03 | Tarea completa con opusplan | La llamada del planificador usa `opus`; la del implementador, la del revisor y la de seguridad, `sonnet` | `test_m03_opusplan_models_per_role` |

## Rechazar el plan

| ID | Escenario | Esperado | Prueba |
|---|---|---|---|
| R01 | `gate reject` en GATE-PLAN (supervised) | Tarea `rejected`; no se crea worktree ni rama; no se llama al implementador | `test_r01_reject_plan_creates_nothing` |
| R02 | `approve` con hash viejo | Error; el gate sigue pendiente y se puede decidir bien después | `test_supervised_stale_hash_is_refused_and_gate_stays` |
| R03 | Rechazar el plan de un GATE crítico en full | Tarea `rejected`; el backlog conserva el motivo crítico | `test_r03_reject_critical_full_plan` |

## Pedir otro plan (`revise`)

| ID | Escenario | Esperado | Prueba |
|---|---|---|---|
| V01 | `revise` con observaciones | El planificador se llama otra vez y recibe el plan anterior y las observaciones; nuevo GATE-PLAN con hash distinto, vuelta 1 | `test_v01_revise_replans_with_feedback` |
| V02 | Aprobar el plan revisado | El implementador recibe el plan NUEVO; la tarea termina | `test_v02_approve_revised_plan_is_implemented` |
| V03 | Aprobar con el hash del plan anterior tras `revise` | Error; el gate sigue pendiente | `test_v03_old_hash_after_revise_is_refused` |
| V04 | `revise` sin observaciones | Error antes de tocar la tarea | `test_v04_revise_requires_feedback` |
| V05 | `revise` en GATE-CIERRE | Error: solo aplica al GATE-PLAN | `test_v05_revise_only_on_plan_gate` |
| V06 | Más vueltas que `gates.max_plan_revisions` | La tarea se rechaza con el motivo | `test_v06_revision_limit` |
| V07 | `revise` de un plan crítico en full; el nuevo plan ya no es crítico | Se cierra el crítico anterior del backlog y full sigue solo hasta `done` | `test_v07_full_critical_revised_continues` |

## Modificar el plan (`edit`)

| ID | Escenario | Esperado | Prueba |
|---|---|---|---|
| E01 | `edit` con un plan válido | No se llama al planificador; vuelve al GATE-PLAN con el plan editado, hash nuevo y "editado por" | `test_e01_edit_returns_to_gate_with_new_hash` |
| E02 | Aprobar el plan editado | El implementador recibe exactamente el plan editado | `test_e02_edited_plan_is_what_gets_implemented` |
| E03 | `edit` con plan inválido (sin pasos, riesgo desconocido, ruta absoluta o con `..`, campo desconocido) | Error; el gate sigue pendiente con el plan original | `test_e03_invalid_edits_are_refused` |
| E04 | `edit` que agrega una ruta secreta (supervised) | El gate nuevo la muestra como advertencia | `test_e04_edit_adding_secret_path_warns` |
| E05 | `edit` que quita la ruta protegida de un plan crítico en full | Deja de ser crítico; full sigue hasta `done` | `test_e05_full_edit_removes_critical` |
| E06 | `edit` que agrega una ruta protegida en full | Vuelve a detenerse como crítico | `test_e06_full_edit_adding_protected_stops_again` |
| E07 | CLI: `gate show --json --out`, editar, `gate edit --plan-file` (incluye archivo UTF-16 de PowerShell) | El ciclo completo funciona por línea de comandos | `test_e07_cli_edit_roundtrip` |

## Plan pensado en el chat (`task new --plan-file`)

| ID | Escenario | Esperado | Prueba |
|---|---|---|---|
| C01 | supervised con plan del chat | No se llama al planificador; el GATE-PLAN muestra "plan de chat"; aprobado, Sonnet implementa | `test_c01_chat_plan_supervised` |
| C02 | full con plan del chat que toca ruta protegida | Se detiene como crítico: un plan del chat no salta las verificaciones | `test_c02_chat_plan_cannot_skip_critical` |
| C03 | verify con plan del chat | Termina sin llamar a ningún agente ni tocar archivos | `test_c03_chat_plan_verify` |
| C04 | Plan del chat inválido | `task new` falla y no crea la tarea | `test_c04_invalid_chat_plan_is_refused` |
| C05 | Tareas derivadas de un plan del chat sin `needs_decision` | Por seguridad cuentan como "requiere decisión": van al backlog | `test_c05_chat_followups_default_to_backlog` |

## Persistencia

| ID | Escenario | Esperado | Prueba |
|---|---|---|---|
| P01 | Base `orq.db` de la versión anterior (sin columna `plan`) | Se migra al abrirla y las tareas viejas siguen funcionando | `test_p01_db_migration_adds_plan_column` |
| P02 | `revise` y `edit` en procesos distintos (cada comando abre y cierra el checkpointer) | El estado se recupera del SQLite de LangGraph | cubierto por V01–E02 (cada `resume` reconstruye el grafo) |

## Reales con Claude (opusplan)

| ID | Escenario | Esperado |
|---|---|---|
| X01 | supervised: Opus planea, `revise` con observaciones | El plan nuevo atiende las observaciones |
| X02 | `edit` del plan revisado y `approve` | Sonnet implementa el plan editado; pruebas en verde; commit solo con lo revisado |
| X03 | supervised con plan escrito en el chat | Sin llamada al planificador; Sonnet implementa y revisa |
