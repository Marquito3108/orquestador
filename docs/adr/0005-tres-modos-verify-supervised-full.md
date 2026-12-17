# 0005. Tres modos: verify, supervised y full

- Estado: aceptado
- Fecha: 2026-12-07
- Origen: manual

## Contexto

Hacen falta tres niveles de autonomía: solo analizar, trabajar con una persona que aprueba cada paso, y trabajar solo
desde el chat sin detenerse por cada duda.

## Decisión

Quién aprueba lo decide el modo de la tarea, no el perfil:

- **verify**: solo analiza y propone. Entrega el plan, las preguntas, las tareas sugeridas (al backlog) y un ADR si hace
  falta. No se crea worktree y no se modifica ningún archivo del proyecto.
- **supervised**: implementa, corre los comandos y revisa, pero cada gate (plan, cierre, intervención) espera a una
  persona. Nada se aprueba solo.
- **full**: autónomo. El orquestador aprueba el plan y el cierre. Las preguntas abiertas, los ADR por revisar y el trabajo
  que requiere decisión van al backlog sin detener la tarea. Las tareas derivadas que no requieren decisión se crean
  solas como nuevas tareas `full` (con tope `max_auto_tasks`). Si se agotan los reintentos, la tarea queda en `deferred`
  y pasa al backlog. `orq auto` ejecuta las tareas `full` pendientes, una crítica no frena a las demás.
- En `full`, solo son críticos y detienen la tarea: un plan de riesgo alto, un plan que toca rutas protegidas o secretas,
  una violación de permisos tras implementar, y los errores de ejecución.

## Consecuencias

- El backlog es la bandeja de decisiones de la persona: `orq backlog list|resolve|promote`.
- `full` sin red de seguridad humana depende de los permisos (ADR 0003) y de los comandos del perfil. Un proyecto sin
  tests configurados cierra en `full` solo con la revisión del agente.
- Una tarea `deferred` se reabre con el mismo `orq run`, sobre el worktree que ya tiene (ADR 0020).
