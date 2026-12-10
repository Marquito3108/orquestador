# 0017. Lucene indexa specs y requerimientos

- Estado: aceptado
- Fecha: 2026-12-10
- Origen: manual
- Enmienda a: 0001, 0004
- Sustituye a: 0016

## Contexto

Sin la prohibición de proceso único del ADR 0001, Apache Lucene es viable para un corpus de documentos: specs, requerimientos y la fuente de verdad escrita de un proyecto. Ahí el texto es lenguaje natural, el índice se puede actualizar y la consulta devuelve un trozo con ranking. No es viable como almacén de tareas ni como índice del código. Los ports (PyLucene, Lucene.NET y el resto) no hacen que un índice entienda varios lenguajes de programación: el código de cada tarea sigue en su worktree. PyLucene arrastra una JVM. El ADR 0004 impide usar como contexto los documentos de decisión hallados dentro del repositorio; una fuente de verdad declarada no es ese hallazgo.

## Decisión

- Esta enmienda precisa el ADR 0001 y el ADR 0004. No los sustituye. El 0001 sigue vigente en LangGraph, `interrupt()`, `checkpoints.sqlite` y `orq.db`. El 0004 sigue vigente en los dos almacenes de ADR, en no escribir ADR dentro del proyecto y en no reescribir un ADR.
- `orq.db` sigue siendo el registro de proyectos, tareas, eventos y backlog. Lucene no lo reemplaza.
- Se permite un índice Apache Lucene, con su JVM, bajo `<ORQ_HOME>/index/<proyecto>/`. Indexa solo documentos declarados en el perfil: specs, requerimientos y la fuente de verdad escrita.
- Esos documentos sí pueden entregarse al agente como contexto, porque el perfil los nombró. Un ADR u otro documento de decisión encontrado en el repositorio y no declarado sigue fuera de contexto.
- No se indexa el código. Cada tarea lee su worktree.
- El ADR 0016 queda sustituido.

## Consecuencias

- El orquestador deja de ser solo Python y dos SQLite: el índice suma una JVM y un directorio por proyecto.
- El índice se reconstruye cuando cambian esos documentos. No se construye uno por worktree.
- La búsqueda de vacantes (Q-201) no entra en esta decisión.
