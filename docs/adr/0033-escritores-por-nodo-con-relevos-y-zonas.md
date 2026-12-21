# 0033. Escritores por nodo, con relevos y reintento por zonas

- Estado: aceptado
- Fecha: 2026-12-21
- Origen: manual
- Enmienda a: 0020, 0021, 0024, 0030

## Contexto

Dos decisiones sobre los escritores llegaron por separado:

- El ADR 0030 hizo de cada escritor un nodo del grafo (`implement`, `tester`, `e2e`, `devops`). Así, si uno se corta,
  `orq run` lo reanuda sin repetir a los que ya terminaron. Además, el tester y el e2e ya no lanzan la suite: la corre
  el orquestador.
- Los ADR 0021 y 0024 los corrían dentro de un solo nodo, con relevos entre ellos, el contexto del explorador, lo
  bloqueado al backlog y reintentos solo de las zonas implicadas. Un agente cortado por tiempo continúa una vez sobre lo
  que ya escribió.

Al integrarlas, el nodo por escritor perdía todo lo del segundo grupo. Además, el ADR 0030 solo apartaba el comando
`test`, pero el ADR 0020 había agregado `e2e`, que también es una suite y también la corre el orquestador. La regla
«Cómo trabajas» todavía pedía a cada escritor correr «los comandos de prueba que tenga».

## Decisión

- Cada escritor es un nodo (ADR 0030). El nodo `implement` abre la vuelta: borra las violaciones de la anterior y arma
  el relevo. En una vuelta de corrección, el relevo conserva lo que hicieron las zonas que no se repiten, marcado como
  «vuelta anterior».
- Cada nodo recibe el contexto del explorador y el relevo de los escritores anteriores de la misma vuelta, y suma el
  suyo (`summary`, `verified`, `blocked`) al estado. Si `orq run` reanuda a un escritor, ese escritor ve el relevo de
  los que ya terminaron.
- `retry_roles` decide qué nodos escriben en la vuelta. Los demás pasan sin llamar al agente.
- El último nodo (`devops`) borra lo que el plan pone en `remove`, manda lo bloqueado al backlog en `full` y calcula el
  diff.
- El corte por tiempo del ejecutor (que corta el árbol de procesos y escribe el log, ADR 0030) lanza `AgentTimeout`.
  Así el grafo pide continuar una vez sobre lo escrito (ADR 0024) antes de dejar la tarea en `failed`.
- `test` y `e2e` son las suites: el tester y el e2e no las reciben ni las ven en su contexto. «Cómo trabajas» pide
  verificar con los comandos que cada uno tiene y no lanzar la suite por otra vía.

## Consecuencias

- Reanudar a un escritor no repite a los anteriores ni pierde su relevo.
- Una vuelta de corrección que solo toca pruebas no llama al implementador.
- `verified` del tester y del e2e suele quedar en compilar: la prueba de verdad es el check del orquestador.
