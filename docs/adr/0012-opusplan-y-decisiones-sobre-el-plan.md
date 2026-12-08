# 0012. opusplan y decisiones sobre el plan: aprobar, rechazar, rehacer o editar

- Estado: aceptado
- Fecha: 2026-12-07
- Origen: manual

## Contexto

Desde el chat se quiere trabajar como `opusplan`: el modelo más capaz piensa el plan y los demás agentes lo ejecutan. El
plan es el punto donde más rinde una corrección: aprobarlo o rechazarlo en bloque obliga a crear otra tarea para cada
ajuste.

## Decisión

- Preset de modelos `opusplan` por omisión: planificador `opus`; implementador y revisor `sonnet`. El init ofrece
  `opusplan`, `opus`, `sonnet` o `personalizado`.
- El GATE-PLAN acepta cuatro decisiones, todas sobre el hash mostrado:
  - `approve`: sigue a implementar.
  - `reject`: termina la tarea; no se crea worktree ni rama.
  - `revise --feedback`: el planificador rehace el plan con el plan anterior y las observaciones.
  - `edit --plan-file`: el plan editado reemplaza al anterior sin llamar al planificador.
- `revise` y `edit` vuelven por `plan -> triage -> gate_plan`: el plan nuevo pasa otra vez por las verificaciones
  críticas y vuelve al gate con hash nuevo. Lo que se implementa es siempre un plan que alguien aprobó tal como se vio.
  Tope: `gates.max_plan_revisions` (5).
- En `full`, revisar o editar un plan crítico cierra los críticos anteriores del backlog. Si el plan nuevo ya no es
  crítico, la tarea sigue sola; si lo es, vuelve a detenerse.
- `task new --plan-file`: el chat (Opus) entrega el plan pensado y el planificador no se llama. Entra por el mismo nodo
  y las mismas verificaciones; en `supervised` pasa por el GATE-PLAN como "plan de chat". Sus tareas derivadas sin
  `needs_decision` se tratan como "requiere decisión" (van al backlog).
- Todo plan que no viene del planificador se valida (`normalize_plan`): campos del esquema, riesgo válido, pasos no
  vacíos y rutas relativas sin `..`.
- Una decisión inválida (hash viejo, `revise` sin observaciones, `revise`/`edit` fuera del GATE-PLAN, plan inválido) se
  rechaza antes de reanudar el grafo: el gate sigue pendiente. Antes, un hash viejo rechazaba la tarea.

## Consecuencias

- Corregir un plan cuesta una llamada al planificador (`revise`) o ninguna (`edit`), no una tarea nueva.
- Con `opusplan`, el costo de Opus se concentra en el plan; la implementación y la revisión usan Sonnet.
- Matriz de pruebas: `docs/pruebas/matriz-gate-plan-y-opusplan.md`.
