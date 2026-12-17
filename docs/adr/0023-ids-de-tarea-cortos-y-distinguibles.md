# 0023. Ids de tarea cortos y distinguibles

- Estado: aceptado
- Fecha: 2026-12-16
- Origen: manual

## Contexto

Los ids eran `T-<fecha>-<hora>-<título>`. Las tareas creadas en el mismo minuto empezaban igual y solo se distinguían
por los últimos dígitos de la hora; las derivadas que nacían en el mismo segundo, solo por un `-0`, `-1`. En el TUI,
en `signals` y en el chat costaba saber de qué tarea se hablaba, y escribir el id a mano era propenso a errores.

## Decisión

- El id es `<n>-<título>` (`14-crear-contrasena`): `n` es una secuencia global del orquestador y el título, en slug,
  se recorta a 28 caracteres. Lo que distingue a una tarea está al principio.
- La secuencia vive en `orq.db` (tabla `counters`) y nunca reutiliza un número, aunque alguien haya creado una tarea
  con `--id` que empiece por él.
- Cualquier comando que recibe una tarea acepta solo el número: `orq run 14` equivale a `orq run 14-crear-contrasena`.
- Las tareas de Jira siguen usando la clave del ticket. `--id` sigue disponible para quien quiera su propio formato.
- Las colas se ordenan por creación y orden de alta, no por el texto del id. Así una derivada no se adelanta a las que
  ya esperaban.
- El TUI muestra el título junto al id, y `orq task status` incluye título, tiempo activo y gasto.

## Consecuencias

- Las tareas con el formato anterior siguen funcionando con su id completo.
- La rama de una tarea es `orq/<n>-<título>`, más corta y legible.
