# 0001. LangGraph orquesta y SQLite persiste

- Estado: aceptado
- Fecha: 2026-12-07
- Origen: manual

## Contexto

Una tarea pasa por varios agentes y puede quedar esperando a una persona durante horas o días. El proceso no puede
quedarse vivo esperando y la tarea tiene que poder reanudarse en otra sesión, desde la consola o desde el chat.

## Decisión

- El flujo de cada tarea es un grafo de LangGraph (`src/orquestador/graph.py`), con un hilo por tarea (`thread_id` = id de la tarea).
- El estado del grafo se guarda con `SqliteSaver` en `<ORQ_HOME>/checkpoints.sqlite`.
- Los datos de dominio (proyectos, tareas, eventos, backlog) van en otro SQLite, `<ORQ_HOME>/orq.db`.
- Los gates usan `interrupt()`. El proceso termina y la tarea se reanuda con `orq gate approve|reject`.
- Un nodo con `interrupt()` no tiene efectos secundarios, porque LangGraph lo re-ejecuta al reanudar. Las escrituras al
  backlog y a los ADR van en nodos previos (`triage`, `escalate`).

## Consecuencias

- No hay servidor: basta Python y dos archivos SQLite.
- Las dos bases son independientes. Borrar `checkpoints.sqlite` pierde la reanudación de las tareas en curso, pero no su historial.
