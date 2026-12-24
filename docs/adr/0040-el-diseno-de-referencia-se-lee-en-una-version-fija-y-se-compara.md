# 0040. El diseño de referencia se lee en una versión fija y se compara al cerrar

- Estado: aceptado
- Fecha: 2026-12-24
- Origen: manual
- Enmienda a: 0013, 0034

## Contexto

Un proyecto con interfaz puede tener su diseño en un prototipo aparte: pantallas, flujos y textos ya validados. El
orquestador no tenía dónde declararlo:

- El corpus (ADR 0017) solo indexa texto, y una captura no entra.
- El validador de UX juzga el plan escrito. Nadie miraba la pantalla construida.
- Si el prototipo está en una carpeta hermana, los escritores no la ven desde su worktree. El planificador sí la ve, pero
  en el estado en que esté ese día, no en la versión validada.
- Un prototipo también es código. Un agente que lo lea entero tiende a copiarlo, aunque no sea código de producción.

## Decisión

- El perfil tiene un bloque opcional `[design]`. Sin él, el flujo es el de siempre.
  - `source`: carpeta del diseño, relativa a la raíz del proyecto. Puede ser su propio repo.
  - `ref`: etiqueta o commit. Una rama no vale, porque se mueve.
  - `paths`: qué se toma de esa versión (capturas, documentos). Es una lista de lo permitido: el código del prototipo no
    se declara ahí y los agentes no lo reciben.
  - `index`: archivo de texto que liga cada id de pantalla con sus imágenes, una pantalla por línea. Sin él, se busca el
    id en el nombre del archivo.
  - `screen_pattern`: expresión regular de los ids de pantalla. No hay ninguno fijo.
  - `components`: a qué componentes aplica. Vacío = los que tienen interfaz.
- El orquestador exporta `paths` de esa versión a `<ORQ_HOME>/design/<proyecto>/<versión>/`. Los agentes que trabajan la
  interfaz la leen ahí y no pueden escribir en ella. La carpeta `source` queda cerrada para ellos, salvo
  que el corpus la declare (una spec puede vivir ahí), y ninguna tarea puede cambiarla. Tampoco entra al mapa de código.
- El plan lista en `screens` las pantallas que toca. Un id del requerimiento que falte en `screens` vuelve al planificador
  una vez, igual que la trazabilidad. Una pantalla sin imagen de referencia se avisa en el GATE-PLAN y, en `full`, queda
  en el backlog: no se da por buena.
- **Comparación visual.** Después de seguridad, si el plan toca pantallas con referencia, el orquestador corre el comando
  `capture` del componente. El comando recibe `ORQ_SCREENS`, `ORQ_WIDTHS` y `ORQ_OUT`, y deja `<id>-<ancho>.png` en esa
  carpeta. El rol **visual** compara cada captura con su referencia: estructura, jerarquía, contenido, estados y textos.
  No compara pixel a pixel.
- Una diferencia grave regresa al implementador con el mismo contador de reintentos. Si se agotan, la tarea no se pierde:
  llega al cierre con las diferencias a la vista y las decide una persona.
- «Hecho de verdad» (ADR 0034) incluye el diseño: con diferencias graves o pantallas sin comparar, `full` no fusiona solo.
- **Precedencia.** La spec y el requerimiento mandan en reglas, datos, permisos y alcance. El diseño manda en
  presentación, navegación, estados y textos que la spec no define. Una diferencia que la spec causa no es un error: se
  reporta aparte. El diseño no cierra dudas de negocio: el PO no lo recibe como fuente.

## Consecuencias

- Cambiar de versión de diseño es cambiar `ref`. Lo que ya se exportó de otra versión no se mezcla.
- Cada proyecto escribe su comando `capture`: el orquestador no sabe qué ruta abre cada pantalla ni con qué herramienta.
  Sin ese comando, el diseño guía al plan y a los escritores, y la comparación queda pendiente y avisada.
- Una tarea de interfaz paga una llamada más por cada grupo de pantallas.
- `capture` corre después de la revisión y no puede cambiar lo revisado: si lo hace, es un hallazgo grave.
- El juicio del rol visual es de un agente [S]. Lo comprobado [V] es que la captura se generó y contra qué imagen se
  comparó.
