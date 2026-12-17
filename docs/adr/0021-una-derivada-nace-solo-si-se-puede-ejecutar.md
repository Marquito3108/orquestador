# 0021. Una derivada nace solo si se puede ejecutar

- Estado: aceptado
- Fecha: 2026-12-17
- Origen: manual
- Enmienda a: 0005, 0019

## Contexto

En `full`, el plan anota seguimientos antes de escribir código y `finalize` los convertía en tareas tal cual. Salían tareas para borrar lo que esa misma tarea ya había borrado, duplicados de otra tarea, paraguas condicionales («cuando exista…») y planes sin archivos. El PO (ADR 0019) no las veía, porque no pasan por el backlog.

Una derivada es una tarea y tiene los mismos estados (`pending`, `running`, `waiting_gate`, `done`, `failed`, `deferred`, `rejected`, `aborted`). `orq signals` solo avisaba cuando entraba en curso.

## Decisión

- Un seguimiento con `needs_decision` o fuera de `full` sigue yendo al backlog.
- En `full`, sin archivos o condicional, va al backlog y no nace tarea.
- Se descarta, y queda una señal `DERIVADA descartada`, si es un borrado, si sus archivos ya están en el diff de la tarea, o si el título o los archivos coinciden con otra tarea del proyecto.
- Lo que queda lo ve el PO con el diff, las otras tareas y el índice. `vigente` crea la tarea. `resuelta` o `sin_respaldo` no. Si el PO no responde, la tarea se crea.
- Lo que el plan lista en `remove` lo borra el orquestador en esa misma tarea, antes del commit.
- Cuando una derivada llega a un estado terminal o a `waiting_gate`, deja una señal `DERIVADA <id> <estado>`. `orq signals` y el progreso de la corrida la muestran.

## Consecuencias

- `verify` y `supervised` no lanzan tareas solas.
- El planificador recibe la lista de trabajo ya registrado para no repetirla. El filtro de `finalize` es el que decide.
