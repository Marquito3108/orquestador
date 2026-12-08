# 0015. Un agente que se pasa de tiempo se reintenta en la misma rama

- Estado: aceptado
- Fecha: 2026-12-08
- Origen: manual

## Contexto

El timeout de un agente (`models.timeout_s`) dejaba la tarea en `failed`. `orq run` solo aceptaba tareas `pending`, así que la única salida era crear otra. Esa tarea nueva nace de la rama base y no ve lo que el agente ya escribió en `orq/<tarea>`.

## Decisión

- `orq run` sobre una tarea `failed` reanuda el paso que no terminó, con el mismo id y el mismo worktree.
- El motivo del fallo se guarda en el backlog como decisión.
- El tope de tiempo se configura por proyecto en `[models] timeout_s`. El valor de fábrica sigue en 1200 s.

## Consecuencias

- El avance sin commit se conserva.
- Una tarea nueva sigue empezando desde la rama base.
