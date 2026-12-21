# 0032. El PO busca la nota en la fuente entera, por los ids del proyecto

- Estado: aceptado
- Fecha: 2026-12-21
- Origen: manual
- Sustituye a: 0029
- Enmienda a: 0017, 0025

## Contexto

El PO (ADR 0025) consulta Lucene antes de dejar una nota abierta, pero la consulta juntaba el título, el detalle y el
requerimiento entero. El parser recortaba a 2000 caracteres y el ranking se iba al pedido de la tarea, no a la duda.
Cada archivo se indexaba cortado a 200 000 caracteres: el final de una spec larga no existía para el índice. El recorte
que recibía el PO eran 400 caracteres alrededor del primer término, a menudo una palabra genérica. Con eso el PO dejaba
abierta una pregunta que la spec ya respondía, o no veía la regla porque estaba después del corte.

El ADR 0029 resolvió esto con una lista fija de prefijos de ids, tomada de un proyecto concreto. Eso ata el orquestador
a ese proyecto, y el ADR 0022 lo prohíbe. En otro proyecto, los ids no se reconocían, y una sigla de esa lista podía
coincidir con algo que no es una spec.

## Decisión

- Un documento largo se indexa entero, partido en trozos con solape. El índice se reconstruye al cambiar esta regla.
- La consulta del PO usa los ids de spec de la nota, su título y su detalle. El requerimiento solo aporta ids si la nota
  no trae ninguno.
- Los ids son los que declara el perfil en `[trace]` (prefijos o `id_pattern`, ADR 0019). Si el perfil no declara
  ninguno, se reconoce la forma genérica `PREFIJO-número` (`REQ-12`, `US-4.1`, `AC-02b`, `SEC-API-7`), sin normas
  conocidas (UTF, ISO, CVE…) ni claves de Jira del proyecto.
- El recorte muestra la ventana del trozo donde coinciden más términos de esa consulta.
- Si el trozo no trae la regla, el PO busca con Grep o Read en los documentos declarados los ids de la nota, con el
  formato que use el proyecto. Una duda que la fuente ya responde se cierra aunque la solicitud de esta tarea no la
  repita.
- El perfil puede declarar `corpus_exclude`: globs del corpus que no se indexan.

## Consecuencias

- El índice de un proyecto con specs largas ocupa más documentos Lucene (un trozo por cada ~12 000 caracteres).
- Hace falta `orq index` o la siguiente búsqueda para reconstruir un índice viejo.
- Un proyecto con ids sin guion (p. ej. `R01`) los declara con `id_pattern`; la forma genérica no los reconoce.
- El corpus sigue siendo lo que el perfil declara: excluir texto desactualizado es decisión del proyecto.
