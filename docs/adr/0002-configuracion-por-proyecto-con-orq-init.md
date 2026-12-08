# 0002. Configuración por proyecto con `orq init`, sin stacks fijos

- Estado: aceptado
- Fecha: 2026-12-07
- Origen: manual

## Contexto

La versión anterior solo admitía repos frontend Angular y backend Spring Gradle registrados a mano. Además tenía comandos,
rutas y agentes atados a esos stacks. El orquestador tiene que poder construir cualquier tipo de proyecto.

## Decisión

- `orq init <ruta>` detecta lenguajes, frameworks, componentes y sus comandos (build, test, lint), y sugiere una arquitectura.
  Pregunta lo que falta (arquitectura, lenguajes, componentes, permisos, modelos, aislamiento) usando lo detectado como respuesta por defecto.
- El resultado es un perfil (`<ORQ_HOME>/projects/<slug>.toml`, validado con pydantic). Es la única configuración por proyecto.
- La arquitectura es una lista abierta (monolito, microservicios, microfrontends, fullstack, monorepo, librería, cli, móvil,
  escritorio, datos-ml, infraestructura, scripts, documentación, nuevo, otro) más notas libres, como "hexagonal + CQRS".
- Los comandos de build, test y lint son los del perfil. No hay presets por tecnología en el código.
- Hay un solo implementador genérico. Lo que cambia por proyecto es el contexto que recibe: la arquitectura, los
  componentes, los permisos y los archivos de convenciones.
- El perfil vive en el orquestador, no dentro del proyecto.

## Consecuencias

- Un proyecto nuevo (carpeta vacía) también se puede configurar, declarando sus componentes en el `init`.
- La detección es heurística: el `init` siempre muestra lo detectado y deja corregirlo.
