# 0037. El ADR del plan sale sin número duplicado y con consecuencias

- Estado: aceptado
- Fecha: 2026-12-24
- Origen: manual

## Contexto

El planificador a menudo pone el número en `adr.title` («ADR 0092: …», «0092 Responsable…»). El orquestador vuelve a
poner el número al escribir el archivo y el encabezado, y el nombre queda `0092-0092-…` o `0092-adr-0092-…`. Además el
esquema del plan no pedía `consequences`, y al escribir el ADR el grafo no pasaba ese campo: la sección «Consecuencias»
quedaba en un guion. En un proyecto real eso obligó a corregir a mano el ADR de varias tareas seguidas.

## Decisión

- El esquema del plan incluye `adr.consequences`. Si `needed` es verdadero, el planificador lo llena.
- Al escribir, el orquestador quita del título el número y la marca ADR, usa ese título en el encabezado y en el
  nombre del archivo, y escribe las consecuencias del plan. Ya no sustituye un texto vacío por un guion.
- El slug del nombre del ADR admite hasta 72 caracteres, para no cortar el título a mitad de palabra.

## Consecuencias

- Un ADR nuevo sale con un solo número y con la sección de consecuencias llena cuando el plan la trae.
- Los ADR ya escritos no se renombran solos: eso sigue siendo una corrección a mano.
