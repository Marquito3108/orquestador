# 0031. El cierre aprobado fusiona la rama de la tarea

- Estado: aceptado
- Fecha: 2026-12-20
- Origen: manual
- Enmienda a: 0008, 0022

## Contexto

Al terminar, el orquestador dejaba el commit en `orq/<tarea>`. El chat volvía a revisar el resultado y fusionaba a mano con `--no-ff`. El ADR 0008 dejaba esa fusión como decisión humana, y el ADR 0022 (antes 0004) impedía que el orquestador escribiera dentro del proyecto, incluidos los ADR que el propio cambio había dejado en `docs/adr/`.

## Decisión

- `workspace.merge_on_close` está apagado por omisión. Encendido, el cierre aprobado fusiona `orq/<tarea>` a la rama base con `--no-ff`, un repo a la vez.
- En `supervised` esa fusión ocurre solo después de aprobar el GATE-CIERRE. Los checks que ya salieron en verde no se vuelven a correr.
- En `full`, el orquestador aprueba el cierre y fusiona solo si el plan es de riesgo bajo. Cualquier otro riesgo espera el GATE-CIERRE.
- Si la aprobación nombra un ADR del proyecto que esta tarea dejó pendiente, el orquestador cambia su `Estado` a `aceptado` y lo incluye en el commit. No acepta un ADR que el cierre no nombró.
- Un conflicto o una base sucia no fusiona. La rama de la tarea se conserva y la tarea queda `failed`.
- La etiqueta de un hito sigue fuera de este paso.

## Consecuencias

- El chat revisa el diff, los checks y el ADR, y aprueba o rechaza el cierre. Ya no corre la suite ni el merge.
- Sin `merge_on_close`, el comportamiento anterior se conserva: la rama queda local y la base no se toca.
