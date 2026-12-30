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
compilar; las suites las corre el orquestador. Levanta el entorno (`setup`) y corre build, test, lint, e2e y audit (audit
es consultivo), luego genera las capturas (`capture`) si la tarea toca pantallas y después el revisor juzga el diff con esa
evidencia a la vista; si lo aprueba, el revisor de seguridad busca riesgos de construcción (ADR 0038) y el rol visual
compara las capturas (ADR 0040 y 0041). Cada hallazgo grave del revisor se clasifica en `code`, `test`, `evidence` o
`decision`: solo `code` y `test` abren vuelta de escritores; `evidence` queda como pendiente (o pausa reanudable si falló el
entorno) y `decision` va al backlog y al cierre sin quemar vueltas. Antes de dejar una nota abierta en el backlog, el PO consulta la solicitud y la fuente de verdad: busca en el índice Lucene por los ids de spec de la nota (los que declara el proyecto), no por el
requerimiento entero, y si el trozo no alcanza lee el documento declarado. Si la fuente ya la responde o no la respalda,
la cierra. No decide si la tarea sigue, y nunca cierra un hueco de trazabilidad, algo fuera de alcance ni algo bloqueado
(ADR 0028). En `verify` el flujo termina en el plan; en `supervised` una persona aprueba cada gate; en `full` el
orquestador sigue y solo se detiene en lo crítico. Si un agente se pasa de su tope, continúa una vez sobre lo que ya
escribió; si vuelve a pasarse, la tarea queda en `failed` y el mismo `orq run` reanuda ese escritor sobre la rama que ya
tenía, sin repetir a los que ya terminaron. Cada reintento rehace solo las zonas implicadas en el fallo, la revisión
siguiente recibe solo lo que cambió desde la anterior más los hallazgos abiertos (conservando ids ya `verified` cuyos
archivos no cambiaron), y `gates.max_task_minutes` pone un tope de tiempo activo a la tarea (ADR 0024 y 0041). Si se agotan
los reintentos, queda en `deferred` con el trabajo sin commitear; el mismo `orq run` la reabre en ese worktree desde el paso
que falló (repite `checks` si fallaron comandos, va a `capture` si faltaba evidencia, o rehace solo las zonas señaladas si fue
revisión/seguridad). Reabrirla, o aprobar un reintento en el GATE-HUMAN, reinicia la huella del fallo y el tope de tiempo
cuenta desde ese momento. Con `workspace.merge_on_close`, el cierre aprobado fusiona `orq/<tarea>` a la rama base con
`--no-ff`. En `supervised` esa fusión espera el GATE-CIERRE; en `full` solo es automática si el plan es de riesgo bajo
y la tarea está hecha de verdad: sin huecos de trazabilidad, con cada id en alcance `verified`, sin nada bloqueado y sin
evidencia ni decisiones pendientes. Si no, espera el GATE-CIERRE, y ese gate lo decide una persona (ADR 0031, 0034 y 0041). Al quedar `done` se retira el worktree
y se conserva la rama. Al cancelar una tarea que ya no está en curso, se retira solo si está limpio o si se indicó
`--discard-worktree`. `failed`, `deferred`, `waiting_gate` y un cierre rechazado conservan el checkout.
Una derivada es una tarea con los mismos estados.
`orq signals` y `orq task status` dicen cuándo entra en curso y cuándo termina (`done`, `failed`, `deferred`, `waiting_gate`, `aborted`).

Cada tarea tiene un id corto, `<n>-<título>` (`14-crear-contrasena`), y basta el número para cualquier comando:
`orq run 14` (ADR 0023).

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
`docs/adr/` de los repos del proyecto y viajan con git (ADR 0036).

## Uso

En Windows el comando es `.\orq.cmd`. En macOS y Linux es `./orq`. Los ejemplos escriben `orq`.

```powershell
orq init C:\ruta\al\proyecto        # interactivo; --yes acepta lo detectado
orq show --project mi-proyecto

orq task new --project mi-proyecto --mode verify --title "Analizar login" --requirement "..."
orq run <tarea>
orq task report <tarea>              # evidencia de cierre: comandos, ids trazados, qué quedó hecho
orq lessons list --project mi-proyecto   # lecciones que aprendieron los agentes (add "..." / clear)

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
orq design --project mi-proyecto         # referencia: versión, pantallas y cuáles no tienen imagen
orq design --project mi-proyecto --check # comprueba captura real en la base configurada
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
   PHP, Ruby, Dart/Flutter, Swift, CMake, Terraform) con sus comandos build, test, lint, e2e y audit, más `setup` (lo
   que levanta la BD o los servicios antes de las pruebas). Se pueden editar, y en proyectos nuevos se pueden agregar
   componentes a mano. Los componentes con su propio `.git` se marcan como repos.
4. **Archivos de convenciones** para los agentes (AGENTS.md, CLAUDE.md, README...).
5. **Corpus Lucene** (opcional): specs y fuente de verdad escrita. Si no hay JDK, el init lo dice y ofrece seguir con el
   corpus vacío. Si hay documentos y JDK, baja Lucene y construye el índice al terminar. Con el corpus propone los
   **prefijos de ids** de la spec a trazar, y cuáles son criterios que exigen prueba. Después pregunta lo de **calidad**
   que aplica al proyecto: idioma y tamaños si hay interfaz, backend real si hay backend, y qué comandos solo avisan.
   Si hay interfaz, pregunta por el **diseño de referencia** (opcional): carpeta, etiqueta o commit, qué se toma de ella,
   el índice de pantallas, el patrón de sus ids y el comando que captura lo construido.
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
  del diff de la tarea y el cierre los acepta (ADR 0036). Los de diseño del orquestador están en `docs/adr/` de este repo.
- Lucene indexa docs declarados (ADR 0017); Graphify indexa el mapa de código bajo `ORQ_HOME` (ADR 0018).
- Si el proyecto numera sus specs, el plan traza cada id del requerimiento con cómo se cumple. Los prefijos son los de
  cada proyecto: el `init` los propone a partir del corpus y no hay ninguno fijo. Un criterio de aceptación
  necesita una prueba que lo cite, y el orquestador lo comprueba. Al cerrar queda una evidencia que separa lo
  comprobado [V] de lo que juzgó un agente [S] (`orq task report`, ADR 0019).
- `[quality]` en el perfil fija lo que se exige a los agentes según el tipo de proyecto: e2e contra el backend real (si
  hay backend), tamaños de pantalla e idioma (si hay interfaz) y qué comandos son consultivos. Los valores por omisión
  son neutros (ADR 0020).
- Los agentes se pasan el relevo: cada escritor recibe el contexto del explorador y lo que hicieron, verificaron y no
  pudieron los anteriores. Si un reintento repite el mismo fallo, se corta. Lo que el revisor rechaza queda como
  lección del proyecto para las siguientes tareas (`orq lessons`, ADR 0021).

- `[design]` en el perfil declara un diseño de referencia (un prototipo, capturas) en una versión fija. Los agentes lo
  siguen y al terminar se compara con lo construido; en reglas de negocio manda la spec (ADR 0040). Ejemplo:

  ```toml
  [design]
  source = "prototipo"             # carpeta relativa a la raíz del proyecto; puede ser su propio repo
  ref = "v1.0"                     # etiqueta o commit, nunca una rama
  paths = ["entrega/capturas"]     # solo esto se entrega a los agentes: capturas y documentos, no código
  index = "entrega/capturas/indice.md"   # una pantalla por línea: su id y sus imágenes
  screen_pattern = 'SCR-\d+'
  components = ["web"]
  preflight_screen = "SCR-1"           # pantalla conocida que ya funciona en el commit base
  capture_static_dir = "public"        # carpeta del componente servida en /
  ```

  Tras aprobar el plan de una tarea que toca pantallas y tiene `capture` configurado, el orquestador prueba `capture` con
  la pantalla de preflight en una copia limpia de la base (las tareas sin pantallas no se detienen aquí). El plan de la
  tarea declara ID, ruta, estado y anchos por pantalla. Al construir, tras pasar `checks` (incluido `e2e`), el orquestador
  captura en una salida nueva antes de llamar al revisor y exige un `<id>-<ancho>.png` válido por cada combinación del plan
  (si `capture` no está configurado, la tarea llega a `GATE-CIERRE` con el aviso de pendiente y nunca se fusiona sola).
  Configura el comando según el [contrato del adaptador `capture`](docs/capture-adapter-contract.md). Axe se
  declara en el plan por pantalla; `[quality].require_axe = true` lo vuelve obligatorio para ese proyecto.

  Un fallo de entorno o de captura conserva la rama y el worktree. Corrige el entorno y usa `orq run <id>` para
  reanudar; si cambió el diff, se vuelven a correr los checks y las capturas. Un fallo de prueba se diagnostica
  por separado (pytest, Vitest, Angular `ng test` y Playwright; un runner no reconocido sigue la vuelta normal sin pausar).
  Solo una diferencia visual grave confirmada abre otra vuelta de implementación. Una revisión inconclusa, una evidencia o
  decisión pendiente, una diferencia visual pendiente o una E2E saltada impide la fusión automática (ADR 0040 y 0041).

- `[stack]` en el perfil declara la pila que necesitan las e2e (ADR 0043): servicios `docker` o `process` con puertos,
  espera de salud (`tcp`, `http` o `cmd`), `depends_on`, secretos al azar (`{secret:n}`, `{secret64:n}`), un artefacto que
  se reconstruye si es anterior al último commit (`prepare` y `artifact`) y datos iniciales (`after_up`). Antes de correr
  los checks, si algún componente tiene `e2e`, el orquestador la levanta (idempotente: reutiliza lo que ya corre con la
  misma especificación y reinicia lo que cambió, como un frontend de otro checkout). Un fallo de la pila pausa la tarea
  por entorno y no cuenta como fallo de código. `stop = "after_checks"` la baja al terminar cada corrida. A mano:
  `orq stack up|down|status --project <slug>`.
- El comando `e2e` puede llevar `{specs}` (ADR 0045): el orquestador lo sustituye por las specs e2e que la tarea creó o
  cambió, por ejemplo `e2e = "npx playwright test {specs}"`. Sin specs de la tarea, la e2e no se ejecuta ni se levanta
  la pila. Sin `{specs}` corre la suite completa. Una e2e que agota `gates.command_timeout_s` pausa la tarea por
  entorno y no gasta una vuelta de agentes.

## Pruebas

```powershell
.venv\Scripts\python.exe -m pytest -q
```

```bash
.venv/bin/python -m pytest -q
```

Matrices de pruebas en `docs/pruebas/`.
