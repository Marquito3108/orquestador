# 0014. En full, si un gate detiene la tarea, el chat reanuda y el motivo queda en el backlog

- Estado: aceptado
- Fecha: 2026-12-08
- Origen: manual

## Contexto

En `full` un plan de riesgo alto, una ruta protegida o una violación de permisos dejaba la tarea esperando a una persona.
Eso corta el trabajo autónomo por algo que se puede revisar después.

## Decisión

- El orquestador sigue deteniéndose en esos casos: no los aprueba solo.
- Quien opera desde el chat los reanuda con `orq gate continue <tarea> <hash> --reason "..."`, sin preguntar al usuario.
- El `--reason` es obligatorio y se guarda en el backlog como decisión, junto con la evidencia del gate (críticos,
  violaciones). La tarea sigue desde ese gate.
- `supervised` no tiene este comando: ahí decide una persona.
- Si el mismo motivo vuelve a detener la tarea, el chat no la reanuda por segunda vez.

## Consecuencias

- `full` termina el trabajo y deja una lista de lo que hay que atender después.
- Un `continue` con hash viejo no escribe nada en el backlog.
