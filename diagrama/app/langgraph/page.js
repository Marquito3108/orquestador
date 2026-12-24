"use client"

import { useMemo, useState } from "react"
import Link from "next/link"
import "./graph.css"

const W = 132
const H = 42

const nodes = {
  START: { x: 28, y: 12, kind: "end", title: "START", writes: ["task_id", "mode", "title", "requirement"], text: "LangGraph entra con el estado inicial de la tarea." },
  prepare: { x: 28, y: 78, kind: "step", title: "prepare", writes: ["workdir", "repos", "retries", "feedback", "cost_usd", "status", "spawned", "commits", "pushed"], text: "Abre la carpeta de planeación. Deja retries en 0 y status en running. retries es un solo contador para checks, review y human." },
  explore: { x: 28, y: 144, kind: "step", title: "explore", writes: ["dossier", "cost_usd"], text: "Si ya hay plan del chat o dossier, no vuelve a leer. Si no, llama al explorador." },
  plan: { x: 28, y: 210, kind: "step", title: "plan", writes: ["plan", "plan_hash", "plan_by", "given_plan", "plan_feedback", "plan_action", "trace_gaps", "cost_usd"], text: "Adopta el plan dado o llama al planificador. Un revise usa plan_feedback. Si el plan deja ids de spec sin cubrir, el planificador lo completa una vez; lo que quede va a trace_gaps." },
  ux: { x: 28, y: 276, kind: "step", title: "ux", writes: ["ux", "cost_usd"], text: "Solo corre si el proyecto tiene interfaz. Si no, no escribe nada." },
  triage: { x: 28, y: 342, kind: "cond", title: "triage", writes: ["critical"], text: "En full anota backlog, incluidos los huecos de trazabilidad y lo fuera de alcance; el PO decide si cada nota queda abierta. La arista mira mode: verify va a finalize." },
  finalize: { x: 220, y: 342, kind: "end", title: "finalize", writes: ["status", "spawned", "commits", "pushed", "evidence", "detail"], text: "Cierra la tarea y escribe la evidencia [V]/[S]. En verify no escribe código: el ADR propuesto va al backlog. Al quedar done se retira el worktree y se conserva la rama. status queda done. Una derivada solo nace si trae archivos, no está hecha ni duplicada, y el PO la deja vigente. Al terminar avisa su estado. commits y pushed van aparte: done no afirma que el push haya salido. Sin push, pushed queda en falso." },
  gate_plan: { x: 28, y: 418, kind: "gate", title: "gate_plan", writes: ["plan_action", "plan_rounds", "plan_feedback", "given_plan", "plan_by", "status", "detail"], text: "interrupt() en supervised, o en full si hay crítico. Sin efectos al lado: el backlog ya se escribió en triage." },
  isolate: { x: 28, y: 494, kind: "step", title: "isolate", writes: ["workdir", "repos"], text: "Crea el worktree de la tarea y guarda su ruta en el estado." },
  write_adr: { x: 220, y: 494, kind: "step", title: "write_adr", writes: ["adr", "baseline"], text: "Si el plan decide un ADR, lo escribe en docs/adr del repo dentro del worktree, con el número reservado en orq.db. Así entra al diff y el cierre lo puede aceptar. En full deja la nota Revisar ADR en el backlog." },
  implement: { x: 28, y: 570, kind: "cond", title: "implement", writes: ["baseline", "changed", "violations", "handoff", "cost_usd"], text: "Escribe por zona; en una vuelta de corrección, solo las zonas de retry_roles. Un agente cortado por tiempo continúa una vez sobre lo que escribió. Cada escritor recibe el contexto del explorador y el relevo de los anteriores (qué hicieron, verificaron y no pudieron). Lo bloqueado va al backlog en full. Si hay violación, la arista mira mode." },
  escalate: { x: 220, y: 548, kind: "step", title: "escalate", writes: ["detail"], text: "Solo full. Anota la violación como crítica y pasa a human." },
  human: { x: 220, y: 624, kind: "gate", title: "human", writes: ["status", "retries", "violations", "feedback", "feedback_hash", "retry_roles", "active_from", "detail"], text: "GATE-HUMAN con interrupt(). Rechazar deja status aborted. Aprobar pone retries en 0, reinicia la huella del fallo, abre todas las zonas y el tope de tiempo de la tarea cuenta desde ahí." },
  checks: { x: 28, y: 646, kind: "cond", title: "checks", writes: ["checks"], text: "Corre setup y luego build, test, lint, e2e y audit, más el check de ids citados en pruebas. Pasa a review si todos los que bloquean quedaron ok; audit es consultivo. Una prueba no ejecutada cuenta como fallo." },
  retry_checks: { x: 400, y: 646, kind: "cond", title: "retry_checks", writes: ["feedback", "retries", "feedback_hash", "retry_roles", "diff_hash", "detail"], text: "Suma el contador compartido retries, guarda el fallo en feedback y atribuye las zonas a rehacer. Corta si se agotó el tiempo de la tarea. Si la huella del fallo es la misma que la vuelta anterior, agota los reintentos." },
  review: { x: 28, y: 722, kind: "cond", title: "review", writes: ["review", "diff_hash", "feedback", "cost_usd"], text: "Revisa el diff por partes como adversario, contrasta el relevo de los escritores y da un veredicto por id. Al rechazar deja lecciones del proyecto. ok exige todas las partes, ningún hallazgo grave y ningún id missing." },
  retry_review: { x: 400, y: 722, kind: "cond", title: "retry_review", writes: ["retries", "feedback_hash", "retry_roles", "detail"], text: "Suma el mismo contador retries cuando la revisión no aprueba y rehace solo las zonas señaladas. El mismo fallo dos veces seguidas corta los reintentos." },
  security: { x: 28, y: 798, kind: "cond", title: "security", writes: ["security", "feedback", "cost_usd"], text: "Solo si review aprobó. Juzga el mismo diff por riesgos de construcción: autorización, secretos, inyección, datos sensibles, sesión y privilegios. Un hallazgo blocker o major rechaza." },
  retry_security: { x: 400, y: 798, kind: "cond", title: "retry_security", writes: ["retries", "feedback_hash", "retry_roles", "detail"], text: "Suma el mismo contador retries cuando seguridad no aprueba y rehace solo las zonas señaladas. El mismo fallo dos veces seguidas corta los reintentos." },
  visual: { x: 28, y: 874, kind: "cond", title: "visual", writes: ["visual", "feedback", "cost_usd"], text: "Solo si el perfil declara [design] y el plan toca pantallas. Corre el comando capture y compara cada captura con su referencia. Una pantalla sin referencia o sin capture se avisa y no se da por buena." },
  retry_visual: { x: 400, y: 874, kind: "cond", title: "retry_visual", writes: ["retries", "feedback_hash", "retry_roles", "detail"], text: "Suma el mismo contador retries y regresa las diferencias al implementador. Agotados los intentos no tira la tarea: pasa a gate_close con las diferencias a la vista." },
  gate_close: { x: 28, y: 950, kind: "gate", title: "gate_close", writes: ["status", "detail", "accept_adr"], text: "Supervised hace interrupt() sobre diff_hash. Full aprueba solo, salvo que fusione a la base (merge_on_close) con plan de riesgo no bajo o tarea sin hecho = sí (huecos, ids sin verified, algo bloqueado): entonces espera a una persona, y gate continue no lo salta." },
  defer: { x: 220, y: 950, kind: "end", title: "defer", writes: ["status", "detail", "evidence"], text: "Full, reintentos agotados. status deferred; el motivo queda en detail y en el backlog, y queda la evidencia. orq run la reabre en el mismo worktree con retries, huella y tope de tiempo en cero, y el implementador recibe el motivo." },
  END: { x: 28, y: 1026, kind: "end", title: "END", writes: ["status"], text: "El hilo termina. El último status queda en checkpoints.sqlite y en orq.db." },
}

const edges = [
  { from: "START", to: "prepare", kind: "fixed" },
  { from: "prepare", to: "explore", kind: "fixed" },
  { from: "explore", to: "plan", kind: "fixed" },
  { from: "plan", to: "ux", kind: "fixed" },
  { from: "ux", to: "triage", kind: "fixed" },
  { from: "triage", to: "finalize", kind: "cond", label: "verify", modes: ["verify"] },
  { from: "triage", to: "gate_plan", kind: "cond", label: "supervised / full", modes: ["supervised", "full"] },
  { from: "gate_plan", to: "plan", kind: "cond", label: "revise / edit", modes: ["supervised", "full"] },
  { from: "gate_plan", to: "END", kind: "cond", label: "reject", modes: ["supervised", "full"] },
  { from: "gate_plan", to: "isolate", kind: "cond", label: "approve", modes: ["supervised", "full"] },
  { from: "isolate", to: "write_adr", kind: "fixed", modes: ["supervised", "full"] },
  { from: "write_adr", to: "implement", kind: "fixed", modes: ["supervised", "full"] },
  { from: "implement", to: "checks", kind: "cond", label: "sin violación", modes: ["supervised", "full"] },
  { from: "implement", to: "escalate", kind: "cond", label: "violación y full", modes: ["full"] },
  { from: "implement", to: "human", kind: "cond", label: "violación", modes: ["supervised"] },
  { from: "escalate", to: "human", kind: "fixed", modes: ["full"] },
  { from: "human", to: "implement", kind: "cond", label: "aprueba", modes: ["supervised", "full"] },
  { from: "human", to: "END", kind: "cond", label: "aborted", modes: ["supervised", "full"] },
  { from: "checks", to: "review", kind: "cond", label: "todos ok", modes: ["supervised", "full"] },
  { from: "checks", to: "retry_checks", kind: "cond", label: "alguno falló", modes: ["supervised", "full"] },
  { from: "retry_checks", to: "implement", kind: "cond", label: "quedan intentos", modes: ["supervised", "full"] },
  { from: "retry_checks", to: "defer", kind: "cond", label: "agotados, full", modes: ["full"] },
  { from: "retry_checks", to: "human", kind: "cond", label: "agotados", modes: ["supervised"] },
  { from: "review", to: "security", kind: "cond", label: "review.ok", modes: ["supervised", "full"] },
  { from: "review", to: "retry_review", kind: "cond", label: "no aprobó", modes: ["supervised", "full"] },
  { from: "retry_review", to: "implement", kind: "cond", label: "quedan intentos", modes: ["supervised", "full"] },
  { from: "retry_review", to: "defer", kind: "cond", label: "agotados, full", modes: ["full"] },
  { from: "retry_review", to: "human", kind: "cond", label: "agotados", modes: ["supervised"] },
  { from: "security", to: "visual", kind: "cond", label: "security.ok", modes: ["supervised", "full"] },
  { from: "security", to: "retry_security", kind: "cond", label: "no aprobó", modes: ["supervised", "full"] },
  { from: "retry_security", to: "implement", kind: "cond", label: "quedan intentos", modes: ["supervised", "full"] },
  { from: "retry_security", to: "defer", kind: "cond", label: "agotados, full", modes: ["full"] },
  { from: "retry_security", to: "human", kind: "cond", label: "agotados", modes: ["supervised"] },
  { from: "visual", to: "gate_close", kind: "cond", label: "coincide / no aplica", modes: ["supervised", "full"] },
  { from: "visual", to: "retry_visual", kind: "cond", label: "difiere", modes: ["supervised", "full"] },
  { from: "retry_visual", to: "implement", kind: "cond", label: "quedan intentos", modes: ["supervised", "full"] },
  { from: "retry_visual", to: "gate_close", kind: "cond", label: "agotados", modes: ["supervised", "full"] },
  { from: "gate_close", to: "finalize", kind: "cond", label: "approve", modes: ["supervised", "full"] },
  { from: "gate_close", to: "END", kind: "cond", label: "rejected", modes: ["supervised"] },
  { from: "defer", to: "END", kind: "fixed", modes: ["full"] },
  { from: "finalize", to: "END", kind: "fixed" },
]

const feliz = ["START", "prepare", "explore", "plan", "ux", "triage", "gate_plan", "isolate", "write_adr", "implement", "checks", "review", "security", "visual", "gate_close", "finalize", "END"]
const hastaPlan = ["START", "prepare", "explore", "plan", "ux", "triage", "gate_plan"]
const hastaImplement = ["START", "prepare", "explore", "plan", "ux", "triage", "gate_plan", "isolate", "write_adr", "implement"]
const colaFeliz = ["checks", "review", "security", "visual", "gate_close", "finalize", "END"]

const paths = {
  verify: {
    feliz: ["START", "prepare", "explore", "plan", "ux", "triage", "finalize", "END"],
  },
  supervised: {
    feliz,
    corregir: [...hastaPlan, "plan", "ux", "triage", "gate_plan", "isolate", "write_adr", "implement", ...colaFeliz],
    rechazar_plan: [...hastaPlan, "END"],
    violacion: [...hastaImplement, "human", "implement", ...colaFeliz],
    agotado: [...hastaImplement, "checks", "retry_checks", "human"],
    rechazar_cierre: [...hastaImplement, "checks", "review", "security", "visual", "gate_close", "END"],
  },
  full: {
    feliz,
    corregir: [...hastaPlan, "plan", "ux", "triage", "gate_plan", "isolate", "write_adr", "implement", ...colaFeliz],
    rechazar_plan: [...hastaPlan, "END"],
    violacion: [...hastaImplement, "escalate", "human", "implement", ...colaFeliz],
    agotado: [...hastaImplement, "checks", "retry_checks", "defer", "END"],
  },
}

const scenarioLabels = {
  feliz: "feliz",
  corregir: "corregir plan",
  rechazar_plan: "rechazar plan",
  violacion: "violación",
  agotado: "reintentos agotados",
  rechazar_cierre: "rechazar cierre",
}

const statuses = [
  ["pending", "blue", "La tarea existe y aún no corre."],
  ["running", "cyan", "El grafo está avanzando."],
  ["waiting_gate", "amber", "Un interrupt() detuvo el proceso."],
  ["done", "green", "finalize cerró la tarea. No afirma que el push haya salido."],
  ["deferred", "magenta", "defer la mandó al backlog. orq run la reabre."],
  ["failed", "red", "No es una arista. Un nodo lanzó error, o el hilo terminó todavía en running."],
  ["rejected", "red", "Un gate rechazó el plan o el cierre."],
  ["aborted", "red", "human rechazó, o task cancel la sacó."],
]

function box(id) {
  const n = nodes[id]
  return { ...n, w: W, h: H, cx: n.x + W / 2, cy: n.y + H / 2 }
}

function pathFor(edge) {
  const a = box(edge.from)
  const b = box(edge.to)
  if (edge.from === "gate_plan" && edge.to === "plan") {
    return `M ${a.x} ${a.cy} C ${a.x - 46} ${a.cy}, ${b.x - 46} ${b.cy}, ${b.x} ${b.cy}`
  }
  if (edge.from === "retry_checks" && edge.to === "implement" || edge.from === "retry_review" && edge.to === "implement" || edge.from === "retry_security" && edge.to === "implement" || edge.from === "retry_visual" && edge.to === "implement") {
    return `M ${a.x + W} ${a.cy} C ${a.x + W + 36} ${a.cy}, 560 ${box("implement").cy}, ${box("implement").x + W} ${box("implement").cy}`
  }
  if (Math.abs(a.cx - b.cx) < 8) return `M ${a.cx} ${a.y + H} L ${b.cx} ${b.y}`
  if (b.y > a.y + H - 4) return `M ${a.cx} ${a.y + H} C ${a.cx} ${a.y + H + 24}, ${b.cx} ${b.y - 24}, ${b.cx} ${b.y}`
  if (b.x > a.x) return `M ${a.x + W} ${a.cy} L ${b.x} ${b.cy}`
  return `M ${a.x} ${a.cy} L ${b.x + W} ${b.cy}`
}

function used(edge, mode) {
  return !edge.modes || edge.modes.includes(mode)
}

export default function LangGraphPage() {
  const [mode, setMode] = useState("full")
  const [scenario, setScenario] = useState("feliz")
  const [step, setStep] = useState(0)
  const [picked, setPicked] = useState("START")
  const route = paths[mode][scenario] ?? paths[mode].feliz
  const current = route[Math.min(step, route.length - 1)]
  const selected = nodes[picked]
  const outgoing = edges.filter((e) => e.from === picked)
  const walked = useMemo(() => {
    const pairs = new Set()
    const last = Math.min(step, route.length - 1)
    for (let i = 0; i < last; i++) pairs.add(`${route[i]}>${route[i + 1]}`)
    return pairs
  }, [route, step])

  function choose(next) {
    const keep = paths[next][scenario] ? scenario : "feliz"
    setMode(next)
    setScenario(keep)
    setStep(0)
    setPicked("START")
  }

  function chooseScenario(next) {
    setScenario(next)
    setStep(0)
    setPicked("START")
  }

  function advance(delta) {
    setStep((n) => {
      const next = Math.max(0, Math.min(route.length - 1, n + delta))
      setPicked(route[next])
      return next
    })
  }

  return (
    <main className="wide">
      <p className="nav"><Link href="/">Flujo de la tarea y el PO</Link></p>
      <h1>Nodos, aristas y estado en LangGraph</h1>
      <p className="lead">
        Cada tarea es un hilo: thread_id es el id de la tarea. El estado es un TaskState.
        Un nodo recibe ese estado y devuelve solo los campos que cambia. LangGraph los mezcla
        y SqliteSaver los guarda en checkpoints.sqlite. Cada escenario recorre una caminata real de las aristas.
      </p>
      <div className="controls">
        {["verify", "supervised", "full"].map((m) => (
          <button key={m} type="button" className={mode === m ? "on" : ""} onClick={() => choose(m)}>{m}</button>
        ))}
        <button type="button" onClick={() => advance(-1)}>Anterior</button>
        <button type="button" onClick={() => advance(1)}>Siguiente nodo</button>
        <span>Paso {step + 1} de {route.length}: {current} · {scenarioLabels[scenario]}</span>
      </div>
      <div className="controls">
        {Object.keys(paths[mode]).map((id) => (
          <button key={id} type="button" className={scenario === id ? "on" : ""} onClick={() => chooseScenario(id)}>{scenarioLabels[id]}</button>
        ))}
      </div>
      <ul className="legend" aria-label="Colores">
        <li><i className="swatch" style={{ borderColor: "#a8a29e", background: "#fff" }} /> nodo</li>
        <li><i className="swatch" style={{ borderColor: "#d97706", background: "#fffbeb" }} /> arista condicional</li>
        <li><i className="swatch" style={{ borderColor: "#6d28d9", background: "#f5f3ff" }} /> interrupt, un gate</li>
        <li><i className="swatch" style={{ borderColor: "#15803d", background: "#f0fdf4" }} /> inicio, cierre o fin</li>
        <li><i className="swatch" style={{ borderColor: "#0f766e", background: "#ccfbf1" }} /> nodo actual del recorrido</li>
      </ul>
      <div className="graphwrap">
        <svg viewBox="0 0 580 1092" role="img" aria-label="Grafo de LangGraph de una tarea">
          <defs>
            <marker id="arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M 0 0 L 10 5 L 0 10 z" fill="#78716c" />
            </marker>
            <marker id="arrowOn" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M 0 0 L 10 5 L 0 10 z" fill="#0f766e" />
            </marker>
          </defs>
          {edges.map((edge, i) => {
            const on = used(edge, mode)
            const hot = on && walked.has(`${edge.from}>${edge.to}`)
            return (
              <g key={i} opacity={on ? 1 : 0.18}>
                <path d={pathFor(edge)} fill="none" stroke={hot ? "#0f766e" : edge.kind === "cond" ? "#d97706" : "#a8a29e"}
                  strokeWidth={hot ? 2.4 : 1.6} markerEnd={hot ? "url(#arrowOn)" : "url(#arrow)"} />
              </g>
            )
          })}
          {Object.entries(nodes).map(([id, n]) => {
            const fill = id === current ? "#ccfbf1" : n.kind === "gate" ? "#f5f3ff" : n.kind === "cond" ? "#fffbeb" : n.kind === "end" ? "#f0fdf4" : "#fff"
            const stroke = id === picked ? "#1c1917" : id === current ? "#0f766e" : n.kind === "gate" ? "#6d28d9" : n.kind === "cond" ? "#d97706" : n.kind === "end" ? "#15803d" : "#a8a29e"
            return (
              <g key={id} onClick={() => setPicked(id)} style={{ cursor: "pointer" }}>
                <rect x={n.x} y={n.y} width={W} height={H} rx={n.kind === "end" ? 18 : 8} fill={fill} stroke={stroke} strokeWidth={id === picked ? 2.6 : 1.8} />
                <text x={n.x + W / 2} y={n.y + 26} textAnchor="middle" fontSize="13" fontFamily="ui-sans-serif, system-ui, sans-serif">{n.title}</text>
              </g>
            )
          })}
        </svg>
        <aside className="inspect" aria-live="polite">
          <h2>Nodo {selected.title}</h2>
          <p>{selected.text}</p>
          <h2>Campos que escribe</h2>
          <p className="chips">{selected.writes.map((f) => <code key={f}>{f}</code>)}</p>
          <h2>Aristas que salen</h2>
          {outgoing.length === 0 ? <p>Ninguna. Es el final del hilo.</p> : (
            <ul>
              {outgoing.map((e) => (
                <li key={e.to + e.label}>
                  {e.kind === "fixed" ? "fija" : "condicional"} → {e.to}{e.label ? ` · ${e.label}` : ""}
                  {e.modes ? ` · ${e.modes.join(", ")}` : ""}
                </li>
              ))}
            </ul>
          )}
          <h2>Estado de la tarea</h2>
          <p>El grafo guarda TaskState. orq.db guarda otro estado, el de la fila de la tarea, después de cada tramo.</p>
          <ul className="states">
            {statuses.map(([name, tone, text]) => (
              <li key={name}><b className={tone}>{name}</b> {text}</li>
            ))}
          </ul>
          <h2>Cómo se reanuda</h2>
          <p>
            En un gate, interrupt() termina el proceso y la fila pasa a waiting_gate.
            orq gate approve o reject reanuda el mismo thread_id. LangGraph vuelve a ejecutar el nodo del gate,
            por eso ese nodo no escribe backlog.
          </p>
        </aside>
      </div>
    </main>
  )
}
