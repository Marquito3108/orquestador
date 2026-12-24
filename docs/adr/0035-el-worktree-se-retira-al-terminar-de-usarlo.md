# 0035. El worktree se retira al terminar de usarlo

- Estado: aceptado
- Fecha: 2026-12-22
- Origen: manual

## Contexto

Cada tarea aislada deja un worktree en `<ORQ_HOME>/wt/<proyecto>/<tarea>`. El orquestador no lo quitaba al cerrar. Los checkouts se acumulan, y un build del frontend puede dejar un `node_modules` propio de cientos de megas. Una tarea `failed` o `deferred` sí necesita ese mismo worktree: `orq run` la reanuda ahí (ADR 0015 y 0026).

## Decisión

- Cuando la tarea queda `done`, el orquestador retira el worktree después del commit, de la fusión y del push. La rama `orq/<tarea>` se conserva.
- `orq task cancel` retira el worktree si la tarea no está `running`. Una corrida en curso sigue usando esa carpeta.
- Si una persona aborta en el gate humano, el worktree también se retira: la tarea ya no se reanuda.
- `failed`, `deferred`, `waiting_gate` y el cierre `rejected` conservan el worktree. En el rechazo del cierre el cambio todavía no está commiteado.
- Antes de `git worktree remove`, se sueltan las junctions y los symlinks. Quitar el enlace no borra el `node_modules` del checkout principal.
- `in_place` y `verify` no crean worktree y no retiran nada.
- Si el retiro falla, la tarea cerrada sigue `done` y el detalle dice que el worktree permanece.

## Consecuencias

- El disco deja de crecer con un checkout por cada tarea ya cerrada.
- Reanudar `failed` o `deferred` sigue viendo el trabajo sin commitear.
- Los worktrees que ya existían antes de esta decisión no se borran solos: hay que retirarlos aparte.
