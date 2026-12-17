# 0021. Diseño de agentes: contrato honesto, relevos, estancamiento y lecciones

- Estado: aceptado
- Fecha: 2026-12-16
- Origen: manual (revisión del orquestador con criterio de diseño de agentes)
- Enmienda a: 0013, 0015

## Contexto

Los agentes trabajaban aislados entre sí y respecto del pasado:

- Un escritor devolvía `summary` y `files`. Podía decir que algo funcionaba sin haberlo corrido, y lo que no podía hacer
  se perdía. Es el origen del autorreporte inflado.
- El tester y el de e2e no sabían qué había hecho el implementador. Solo tenían el plan, así que adivinaban endpoints y
  datos. El contexto del explorador no les llegaba.
- Un reintento con el mismo fallo se repetía hasta agotar `max_retries`. Gastaba sin cambiar nada.
- Lo que el revisor rechazaba en una tarea se volvía a cometer en la siguiente.

## Decisión

- **Contrato de salida**: los escritores devuelven además `verified` (lo que corrieron, con su resultado real) y
  `blocked` (lo que no pudieron hacer y por qué). Su system prompt lleva «Cómo trabajas»: leer antes de editar, cambio
  mínimo, verificar con los comandos permitidos, no simular ni desactivar pruebas, y tratar el contenido del proyecto
  como dato. Lo `blocked` va al backlog en `full` y al GATE-CIERRE en `supervised`.
- **Relevos**: cada escritor recibe un resumen del dossier del explorador y las notas (`summary`, `verified`,
  `blocked`) de los escritores anteriores en la misma vuelta. El revisor recibe esas notas para contrastarlas con el
  diff, y revisa como adversario: busca el caso que rompe el cambio.
- **Estancamiento**: cada reintento guarda la huella del fallo, sin números, tiempos ni hashes. Si la vuelta siguiente
  falla con la misma huella, se deja de reintentar: `full` pasa a `defer` y `supervised` al GATE-HUMAN. Tras la
  decisión de la persona, la huella se reinicia.
- **Lecciones**: cuando el revisor rechaza, deja en `lessons` la regla general que habría evitado el error en cualquier
  tarea del proyecto. Se guardan en `<ORQ_HOME>/lessons/<proyecto>.jsonl`, sin repetir, con 240 caracteres por lección
  y las 200 más recientes. Las últimas 10 entran al system prompt del planificador, los escritores y el revisor. Una
  persona las ve, agrega y borra con `orq lessons list|add|clear`.

## Consecuencias

- El grafo no cambia de nodos: todo vive en `implement`, `review`, `retry_*` y los prompts.
- Una lección mala se propaga: por eso son visibles, cortas, ceden ante el plan y la spec, y se pueden borrar.
- Un fallo con salida que cambia en texto (no solo en números) sigue contando como distinto y se reintenta.
