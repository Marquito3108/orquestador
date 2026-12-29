# 0043. El orquestador levanta la pila de las pruebas e2e

- Estado: aceptado
- Fecha: 2026-12-28
- Origen: manual
- Enmienda a: 0015, 0020, 0041

## Contexto

Las e2e de un proyecto con base de datos, proxy, backend y frontend necesitan toda esa pila arriba. El orquestador solo
corría el comando `e2e` y esperaba que alguien hubiera levantado lo demás. En un proyecto real (monolito Java con gRPC,
frontend Angular y repos separados) eso dejó, durante semanas, tareas cuyo único pendiente era "e2e sin ejecutar": quince
de las últimas veinticinco tareas que no llegaron a `done` terminaron cerradas a mano por eso.

`commands.setup` (ADR 0015) no alcanzaba: corre en cada tarea aunque no haya e2e, espera a que el proceso termine (un
servidor lo colgaba), no sabe de dependencias, de secretos ni de reutilizar lo que ya corre, y nadie lo baja.

## Decisión

- **`[stack]` en el perfil.** Declara `[[stack.services]]` (`docker` o `process`) con `image`/`command`, `ports`,
  `volumes`, `env`, `depends_on`, espera de salud (`ready.tcp`, `ready.http` o `ready.cmd`, con tiempo máximo), `cwd`
  (`component:<nombre>` = el checkout de la tarea, `project:<ruta>` = el del proyecto), `prepare` y `artifact`, y
  `after_up`. `[[stack.files]]` copia un archivo del proyecto con reemplazos (por ejemplo, la dirección del backend para un
  proxy dentro de Docker). `stop = "after_checks"` baja la pila al terminar la corrida de comandos; por omisión queda
  arriba (`never`).
- **Marcadores.** `{secret:n}` (hex) y `{secret64:n}` (32 bytes en base64) se generan al azar, se guardan solo en el estado
  del orquestador y valen igual en todos los servicios; `{container:servicio}`, `{artifact:servicio}`, `{file:nombre}`
  y `{state}`. Ningún secreto va al perfil ni al repo del proyecto.
- **Idempotente y consciente del checkout.** Cada servicio tiene una huella (comando, entorno, imagen, `cwd`, artefacto y
  la generación de sus dependencias). `up` reutiliza lo que corre con la misma huella y reinicia lo que cambió y a sus
  dependientes. Un servicio `component:<nombre>` sirve el código de la tarea, no el de otra.
- **Artefactos al día.** Si `artifact` (glob desde `cwd`) falta o es anterior al último commit del repo, se corre
  `prepare`. Sin `prepare`, es un error.
- **Procesos desacoplados.** Un `process` arranca con su salida en `<estado>/<servicio>.log` y sin ventana; el orquestador
  lo sigue por su puerto de espera, porque en Windows el PID del shell intermedio termina antes que el servidor.
- **Cuándo corre.** `checks` levanta la pila antes de los comandos solo si algún componente presente en la copia tiene
  `e2e`. Si no levanta, la tarea se pausa por entorno (reanudable con `orq run`), no cuenta como fallo de código y no gasta
  reintentos (ADR 0041). `orq stack up|down|status` hace lo mismo a mano.

## Consecuencias

- Una e2e deja de ser "sin ejecutar" por falta de pila: el orquestador la ejecuta y el revisor recibe esa evidencia.
- Cada proyecto describe su pila en su perfil; el orquestador no sabe de ninguna en particular. Docker debe estar abierto
  si hay servicios `docker`; si no, el error lo dice.
- Un servidor que no responde falla con la cola de su log, no con un timeout mudo.
- `setup` sigue existiendo para lo que termina solo (migraciones, instalar dependencias). La pila es para lo que queda corriendo.
- La pila se levanta en la máquina de quien corre el orquestador: puertos fijos del perfil, sin aislamiento entre tareas
  simultáneas del mismo proyecto. Dos tareas que usen la misma pila a la vez se pisan.
