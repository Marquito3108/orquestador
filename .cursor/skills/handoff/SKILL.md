---
name: handoff
description: "Genera un handoff de sesión (objetivo, dónde me quedé, archivos, cambios, fallas, siguiente paso) más la configuración completa del chat para migrar a uno nuevo. Úsala al pedir 'handoff', 'pásalo', 'cierra sesión', 'migrar chat' o 'contexto saturado'."
---

# Handoff

Objetivo: dejar el estado del trabajo listo para que otra sesión, otro agente o yo mismo lo retome sin releer toda la conversación.

## Cuándo se usa
- El usuario pide "handoff", "hazme el handoff", "pásalo a otra sesión", "cierra sesión", "resumen para retomar".
- Antes de cambiar de agente/sesión, o cuando el contexto ya va muy largo.
- "Contexto saturado", "migra el chat", "pásalo a un chat nuevo": el handoff incluye además la sección 7 (configuración del chat) completa.

## Paso 1 — Reunir evidencia (no inventar)
1. Revisar la conversación actual: objetivo pedido, decisiones, errores vistos.
2. Si hay repo/shell disponible, confirmar con evidencia real:
   - `git status --short`
   - `git diff --stat` (y `git diff --staged --stat`)
   - `git log --oneline -5`
   - rama actual: `git branch --show-current`
3. Si un dato no se puede confirmar, se marca **[SIN CONFIRMAR]**. Nunca se presenta una suposición como hecho.
4. Reunir la configuración del chat (para la sección 7):
   - Skills cargadas o invocadas en la conversación (p. ej. la skill del orquestador / "chat orq"): nombre exacto y para qué se usa.
   - Reglas e instrucciones que el usuario fijó en este chat (rol, modo de trabajo, restricciones, gates, idioma, formato).
   - Decisiones vigentes que condicionan el trabajo (repos permitidos y de solo lectura, modelos/effort, entornos, herramientas prohibidas).
   - Conectores/herramientas en uso (Jira, GitHub, Drive, shell, carpetas conectadas).
   - Proyecto de Claude en el que está el chat, si aplica.
   - Solo lo que aparece en la conversación; lo demás va **[SIN CONFIRMAR]**.

**Checkpoint:** si falta el objetivo o el siguiente paso y no se deduce de la conversación, preguntar en una sola línea antes de generar.

## Paso 2 — Generar el handoff con EXACTAMENTE estas 7 secciones

```markdown
# HANDOFF — <proyecto/tarea> — <YYYY-MM-DD HH:mm>

## 1. Objetivo
<1–2 líneas: qué se busca lograr y criterio de "terminado">

## 2. Dónde me quedé
<estado actual en 2–4 bullets: qué ya funciona, en qué paso exacto se detuvo, rama>

## 3. Archivos en uso
- `ruta/relativa/archivo.ts` — <para qué / qué parte importa>

## 4. Qué cambió
- `ruta/archivo` — <cambio concreto> (commit `abc123` | sin commit)

## 5. Qué falló y por qué
- **Falla:** <síntoma / error literal corto>
  **Causa:** <causa confirmada | hipótesis [SIN CONFIRMAR]>
  **Intentado:** <qué se probó y resultado>

## 6. Siguiente paso
1. <acción concreta y verificable, con comando si aplica>
   **Verificación:** <cómo saber que quedó>

## 7. Configuración del chat
**Skills activas:**
- `<nombre-skill>` — <para qué se usa en esta tarea>

**Reglas vigentes:**
- <regla fijada por el usuario, literal o casi literal>

**Decisiones que condicionan el trabajo:**
- <repos/carpetas permitidos y de solo lectura, modelo/effort, entorno, etc.>

**Conectores / herramientas:**
- <Jira, GitHub, shell, carpetas conectadas…>

**Prompt de arranque para el chat nuevo:**
> Retomo trabajo desde un handoff. Carga la skill `<nombre-skill>` [y `<otras>`]. Aplica estas reglas: <resumen 1–3 líneas>. Lee el handoff completo, verifica el estado (sección "Al retomar un handoff") y arranca por la sección 6.
```

## Reglas
- Directo y abreviado; bullets, sin relleno.
- Rutas relativas al repo; nombres de archivo exactos.
- Errores: copiar el mensaje clave literal (corto), no parafrasearlo.
- Distinguir siempre **confirmado** vs **[SIN CONFIRMAR]**.
- Si no hubo fallas: escribir "Ninguna" en la sección 5 (no omitirla).
- El siguiente paso debe ser UNO principal y accionable; opcionales aparte como "Después".
- No incluir secretos, tokens ni credenciales (aunque aparezcan en logs o .env), tampoco en la sección 7.
- Sección 7: si no se usó ninguna skill, escribir "Ninguna"; nunca inventar skills, reglas ni conectores que no aparezcan en la conversación.
- El prompt de arranque debe poder pegarse tal cual como primer mensaje del chat nuevo, junto con el handoff.

## Paso 3 — Entrega
- Por defecto: mostrar el handoff en el chat en un bloque markdown listo para copiar.
- Si el usuario lo pide o hay repo con shell: guardar como `HANDOFF.md` en la raíz del repo (o la ruta que indique). No hacer commit salvo que lo pida.

## Al retomar un handoff
Si el usuario pega un handoff para continuar:
1. Leerlo completo.
2. Aplicar la sección 7: cargar las skills listadas y adoptar las reglas y decisiones vigentes. Si una skill no está disponible, avisarlo antes de seguir.
3. Verificar con `git status` / `git log` que el estado coincide; reportar diferencias antes de actuar.
4. Arrancar por la sección 6 (Siguiente paso), respetando la verificación indicada.
