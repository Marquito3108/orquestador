# orquestador

Orquestador multiagente que no está atado a ningún stack, sobre LangGraph y SQLite. Cada proyecto se configura una vez
con `orq init`, que registra su arquitectura, lenguajes, componentes y comandos, permisos, modelos, espacio de trabajo,
publicación de cambios y Jira. Después recibe tareas en uno de tres modos.

## Skills

Las skills del chat viven en `skills/` y también en `.cursor/skills/` y `.claude/skills/`, para que Cursor y Claude las
carguen al abrir el repo en Windows o en macOS.

| Skill | Para qué |
|---|---|
| `orq-chat` | Opera este orquestador desde el chat: init, verify, supervised, full, gates y Jira. |
| `handoff` | Deja el estado de la sesión listo para retomarlo en otro chat. |

En Windows el lanzador es `orq.cmd`. En macOS y Linux es `./orq`.

| Modo | Qué hace | Quién aprueba |
|---|---|---|
| `verify` | Analiza y propone (plan, preguntas, tareas sugeridas, ADR). No toca archivos. | Nadie: el plan es el entregable |
| `supervised` | Planea, implementa en una rama aislada, corre los comandos del proyecto y revisa. | Una persona, en cada gate |
| `full` | Lo mismo, de forma autónoma. Lo que necesita decisión va al backlog sin detenerse. Si un caso crítico lo para, el chat anota el motivo en el backlog y lo reanuda. | El orquestador; el chat reanuda los paros |

No hay tope de archivos por tarea: los cambios grandes se revisan por partes (ADR 0006).

El trabajo se reparte entre agentes. El explorador lee el proyecto, el planificador (Opus) arma el plan y, si hay interfaz,
un validador de UX lo juzga. Tras aprobarlo, escriben por separado el implementador (código), el tester (pruebas), el de
e2e y devops (infraestructura): cada uno solo en los archivos de su zona. El tester y el e2e escriben las pruebas y pueden
compilar; la suite la corre el orquestador (build, test y lint). El
revisor juzga el diff y, si lo aprueba, el revisor de seguridad busca riesgos de construcción. Antes de dejar una nota abierta en el backlog, el PO consulta la solicitud y la fuente de
verdad: busca en el índice Lucene por la nota (no por el requerimiento entero) y, si el trozo no alcanza, lee el
documento declarado. Si la fuente ya la responde o no la respalda, la cierra. No decide si la tarea sigue. En `verify` el flujo termina en el plan; en `supervised` una persona aprueba cada gate; en `full`
el orquestador sigue y solo se detiene en lo crítico. Si un agente se pasa de tiempo, la tarea queda en `failed` y el mismo `orq run` reintenta ese escritor sobre la rama que ya tenía, sin repetir a los que ya terminaron. Con `workspace.merge_on_close`, el cierre aprobado fusiona `orq/<tarea>` a la rama base con `--no-ff`. En `supervised` esa fusión espera el GATE-CIERRE; en `full` solo es automática si el plan es de riesgo bajo. Si se agotan los reintentos, queda en `deferred` con el trabajo sin commitear; el mismo `orq run` la reabre en ese worktree y vuelve a implementar. Al quedar `done`, o al cancelar una tarea que ya no está en curso, el orquestador retira el worktree y conserva la rama. `failed`, `deferred`, `waiting_gate` y un cierre rechazado lo conservan. Una derivada es una tarea con los mismos estados. `orq signals` y `orq task status` dicen cuándo entra en curso y cuándo termina (`done`, `failed`, `deferred`, `waiting_gate`, `aborted`).

## Instalación

Windows:

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

macOS y Linux:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
chmod +x orq
```

El lanzador de Windows es `orq.cmd` y el de macOS/Linux es `orq`; los dos usan el Python del `.venv`. `orq.exe` de
`.venv\Scripts` puede estar bloqueado por la política del equipo. También funciona `python -m orquestador`.

SQLite y LangGraph entran con ese `pip install`. No se piden otra vez en el init. Lucene necesita un JDK 21 (`java` y
`javac`) ya instalado; si no está, el init avisa y puede seguir sin índice. Graphify no se instala a mano: el init
pregunta y, si se acepta, lo baja solo (hace falta internet).

Los datos van en `ORQ_HOME`. Por defecto es `%LOCALAPPDATA%\orq` en Windows y `~/.local/share/orq` en Linux/macOS, e
incluye perfiles, `orq.db`, checkpoints, worktrees y logs de los agentes. Los ADR de cada proyecto NO van ahí: viven en
`docs/adr/` de los repos del proyecto y viajan con git (ADR 0026).

## Uso

En Windows el comando es `.\orq.cmd`. En macOS y Linux es `./orq`. Los ejemplos escriben `orq`.

```powershell
orq init C:\ruta\al\proyecto        # interactivo; --yes acepta lo detectado
orq show --project mi-proyecto

orq task new --project mi-proyecto --mode verify --title "Analizar login" --requirement "..."
orq run <tarea>

# supervised: la tarea se detiene en cada gate
orq gate show <tarea>
orq gate approve <tarea> <hash8>     # o: gate reject <tarea> --reason "..."

# en el GATE-PLAN también se puede pedir otro plan o editarlo (vuelve al gate con hash nuevo)
orq gate revise <tarea> <hash8> --feedback "..."
orq gate show <tarea> --json --out plan.json
orq gate edit <tarea> <hash8> --plan-file plan.json

# plan pensado en el chat: no se llama al planificador; pasa por las mismas verificaciones
orq task new --project mi-proyecto --mode supervised --title "..." --requirement "..." --plan-file plan.json

# full: el orquestador ejecuta, se aprueba y lanza las tareas derivadas
orq task new --project mi-proyecto --mode full --title "..." --requirement "..."
orq auto --project mi-proyecto
orq backlog list --project mi-proyecto
orq backlog promote <id> --mode supervised   # o: backlog resolve <id> --note "..."

# Jira (si se conectó en el init)
orq jira test --project mi-proyecto
orq jira inbox --project mi-proyecto
orq jira take PROJ-123 --mode supervised

orq tui                              # panel en vivo (se abre solo en otra terminal)
orq tui --autostart off              # no abrirlo automáticamente
orq adr list                         # ADR del diseño del orquestador
orq adr list --project mi-proyecto   # ADR del proyecto: dónde están, último número y qué falta por subir
orq adr migrate --project mi-proyecto # una sola vez: copia al repo los ADR que había en ORQ_HOME/adr/<slug>
orq graph                            # grafo LangGraph en Mermaid
orq map --project mi-proyecto        # mapa de código Graphify (bajo ORQ_HOME)
orq map --project mi-proyecto --query "how does auth reach vacantes"
```

## El TUI

Al usar cualquier comando se abre, una sola vez, una terminal aparte con el panel en vivo: tareas, gates pendientes con
el comando para aprobarlos, backlog abierto y últimos eventos. Es de solo lectura y se ajusta al alto de la ventana. Se
desactiva en el init, con `tui --autostart off`, `--no-tui` o `ORQ_NO_TUI=1`.

## Qué pregunta `init`

1. **Proyecto**: nombre y qué es o qué se quiere construir.
2. **Arquitectura**: monolito, microservicios, microfrontends, fullstack, monorepo, librería, cli, móvil, escritorio,
   datos-ml, infraestructura, scripts, documentación, nuevo u otro. Se le añaden notas libres, como "hexagonal + CQRS".
3. **Lenguajes y componentes**: detectados por manifiesto (npm/pnpm/yarn/bun, Python, Gradle, Maven, Go, Rust, .NET,
   PHP, Ruby, Dart/Flutter, Swift, CMake, Terraform) con sus comandos build, test y lint. Se pueden editar, y en
   proyectos nuevos se pueden agregar componentes a mano. Los componentes con su propio `.git` se marcan como repos.
4. **Archivos de convenciones** para los agentes (AGENTS.md, CLAUDE.md, README...).
5. **Corpus Lucene** (opcional): specs y fuente de verdad escrita. Si no hay JDK, el init lo dice y ofrece seguir con el
   corpus vacío. Si hay documentos y JDK, baja Lucene y construye el índice al terminar.
6. **Permisos**: perfil estricto, equilibrado o autónomo, más rutas de escritura, protegidas y secretas, comandos
   permitidos, red y modos permitidos.
7. **Modelos**: motor (`claude`, o `fake` para ensayos sin costo) y preset por rol. Por omisión `opusplan`: Opus
   planea; Sonnet implementa y revisa. También `opus`, `sonnet` o `personalizado`.
8. **Git**:
   - Aislamiento: `worktree` (rama `orq/<tarea>`, no toca tu copia de trabajo), `multi_repo` (un worktree por cada repo
     de componente que toca la tarea) o `in_place`. Si el proyecto no usa git, ofrece inicializarlo.
   - Si hace commit.
   - **Si puede subir cambios**: push solo de `orq/<tarea>`, nunca a la rama base; con qué remote y en qué modos. Por
     omisión no sube.
9. **Jira**: sitio, correo, variable de entorno del token (el token nunca se guarda), proyectos, JQL de la bandeja,
   etiqueta para que `auto` tome tickets solo, modo de esos tickets, permiso de escritura (solo leer, comentar, o
   comentar y mover) y una prueba de conexión opcional.
10. **Mapa de código (Graphify)**: instala Graphify bajo `ORQ_HOME` y construye el grafo AST del proyecto (calls/imports).
    El explorador lo usa como contexto. No escribe el grafo dentro del repo; Obsidian no forma parte del runtime.
11. **TUI**: si se abre solo en otra terminal.

## Diseño

Ver `docs/adr/` (ADR propios del orquestador). En resumen:

- LangGraph orquesta. El estado de cada tarea vive en `checkpoints.sqlite` y los datos de dominio en `orq.db`.
- Los permisos se aplican en dos capas: las herramientas que recibe el agente y la verificación del diff por el
  orquestador.
- Los agentes corren aislados de la configuración personal de Claude: sin hooks, MCP ni skills del usuario (ADR 0010).
- Git solo lo ejecuta el orquestador. Se commitea exactamente lo revisado; los artefactos de build y pruebas se ignoran.
- Los ADR del proyecto viven en `docs/adr/` de sus repos, una serie por proyecto; el orquestador los escribe dentro
  del diff de la tarea y el cierre los acepta (ADR 0026). Los de diseño del orquestador están en `docs/adr/` de este repo.
- Lucene indexa docs declarados (ADR 0017); Graphify indexa el mapa de código bajo `ORQ_HOME` (ADR 0018).

## Pruebas

```powershell
.venv\Scripts\python.exe -m pytest -q
```

```bash
.venv/bin/python -m pytest -q
```

Matrices de pruebas en `docs/pruebas/`.
