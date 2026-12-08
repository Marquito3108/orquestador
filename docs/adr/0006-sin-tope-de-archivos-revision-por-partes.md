# 0006. Sin tope de archivos: la revisión se hace por partes

- Estado: aceptado
- Fecha: 2026-12-07
- Origen: manual

## Contexto

El orquestador anterior rechazaba cualquier cambio de más de 10 archivos y recortaba el diff en silencio antes de
pasarlo al revisor. Eso impide migraciones, renombres masivos o generar un proyecto nuevo, y deja partes del cambio sin
revisar sin que nadie lo sepa.

## Decisión

- No hay límite de archivos por tarea.
- git se invoca por lotes de rutas (60 por llamada), así el número de archivos no choca con el largo máximo de la línea
  de comandos.
- El diff se reparte en partes de hasta 150 000 caracteres y cada parte va a una llamada del revisor, que recibe la lista
  completa de archivos y sabe qué parte está viendo. El cierre se aprueba solo si TODAS las partes se aprueban.
- Un único archivo de más de 120 000 caracteres se revisa recortado (inicio y final) y se reporta como recortado: no se
  rechaza. En `full` queda una decisión en el backlog para revisarlo a mano.

## Consecuencias

- Un cambio grande cuesta más llamadas al revisor (una por parte); el costo crece con el tamaño del cambio, no se
  bloquea.
- Lo que no se revisó completo queda siempre a la vista: en el gate, en el reporte y en el backlog.
