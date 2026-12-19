# 0022. El PO busca la nota en la fuente entera

- Estado: aceptado
- Fecha: 2026-12-19
- Origen: manual
- Enmienda a: 0017, 0019

## Contexto

El PO (ADR 0019) consulta Lucene antes de dejar una nota abierta, pero la consulta juntaba el título, el detalle y el requerimiento entero. El parser recortaba a 2000 caracteres y el ranking se iba al pedido de la tarea, no a la duda. Cada archivo se indexaba cortado a 200 000 caracteres: el final de una spec larga no existía para el índice. El recorte que recibía el PO eran 400 caracteres alrededor del primer término, a menudo una palabra genérica. Con eso el PO dejaba abierta una pregunta que la spec ya respondía, o no veía la regla porque estaba después del corte.

## Decisión

- Un documento largo se indexa entero, partido en trozos con solape. El índice se reconstruye al cambiar esta regla.
- La consulta del PO usa los identificadores de la nota (`INV-*`, `CT-*`, `R0*`, `RN-*` y parecidos), el título y el detalle. El requerimiento solo aporta identificadores si la nota no trae ninguno.
- El recorte muestra la ventana del trozo donde coinciden más términos de esa consulta.
- Si el trozo no trae la regla, el PO busca con Grep o Read en los documentos declarados. Una duda que la fuente ya responde se cierra aunque la solicitud de esta tarea no la repita.
- El perfil puede declarar `corpus_exclude`: globs del corpus que no se indexan.

## Consecuencias

- El índice de un proyecto con specs largas ocupa más documentos Lucene (un trozo por cada ~12 000 caracteres).
- Hace falta `orq index` o la siguiente búsqueda para reconstruir un índice viejo.
- El corpus sigue siendo lo que el perfil declara: excluir `entrada/` u otro texto desactualizado es decisión del proyecto.
