# 0026. Una tarea deferred se reabre con orq run

- Estado: aceptado
- Fecha: 2026-12-16
- Origen: manual

## Contexto

En `full`, agotar los reintentos termina el grafo en `defer`: la tarea queda `deferred`, el motivo va al backlog y el worktree sigue con el diff sin commitear. `orq run` solo aceptaba `pending` y `failed`. `orq gate` solo reanuda un `waiting_gate`. No había forma de seguir esa tarea.

## Decisión

- `orq run` sobre una tarea `deferred` la reabre: mismo id, mismo worktree, reintentos en cero, y el siguiente paso es implementar.
- El grafo ya está en el final, así que no se reanuda un nodo a medias. El checkpoint se actualiza como si `isolate` acabara de terminar, y de ahí se entra a `implement`.
- Si la carpeta del worktree ya no existe, `orq run` lo dice y no toca el checkpoint.
- `orq gate` sobre una `deferred` indica que hay que usar `orq run`. No finge un gate.

## Consecuencias

- El trabajo sin commit se conserva y puede llegar a checks, revisión y commit.
- Autopilot sigue sin reabrir solas las tareas `deferred`. La reapertura es explícita.
