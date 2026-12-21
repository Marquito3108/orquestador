# 0030. El tester escribe y el orquestador corre la suite

- Estado: aceptado
- Fecha: 2026-12-19
- Origen: manual
- Enmienda a: 0013, 0015

## Contexto

El tester y el e2e tienen el mismo tope que el resto de los agentes (`models.timeout_s`). Además de escribir las pruebas, lanzaban la suite completa del proyecto, y después el orquestador volvía a correr ese mismo comando en `checks`. En una suite larga el tester llegaba al tope, la tarea quedaba `failed` y no se guardaba su log. El reintento repetía el nodo `implement` entero, así que el implementador volvía a correr aunque ya hubiera terminado.

## Decisión

- El tester y el e2e escriben sus pruebas y pueden compilar. No reciben el comando `test` del perfil. El orquestador corre build, test y lint en `checks`, con `gates.command_timeout_s`.
- Cada escritor es un nodo del grafo: `implement`, `tester`, `e2e`, `devops`. Si uno se pasa de tiempo, `orq run` reanuda ese nodo, en el mismo worktree, y no repite a los escritores que ya terminaron.
- Si el agente supera el tope, el orquestador corta su árbol de procesos y escribe el log de esa pasada, con lo que alcanzó a salir.
- `models.timeout_s` sigue siendo el mismo para todos los agentes.

## Consecuencias

- El tiempo del tester cubre escribir las pruebas. El tiempo de la suite lo mide el tope de comandos.
- Una tarea que falló antes de este cambio y quedó detenida en `implement` reanuda en el implementador y sigue por los escritores siguientes.
