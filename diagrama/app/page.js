import Link from "next/link"
import "./globals.css"

function Node({ tone = "", kicker, title, text, children }) {
  return (
    <article className={`node ${tone}`}>
      {kicker ? <span className="kicker">{kicker}</span> : null}
      <strong>{title}</strong>
      {text ? <span className="detail">{text}</span> : null}
      {children}
    </article>
  )
}

function Down({ children }) {
  return <p className="down">{children}</p>
}

const spine = [
  ["prepare", "Abre la carpeta de la tarea"],
  ["explore", "Explorador. Solo lee el proyecto"],
  ["plan", "Planificador. Arma el plan"],
  ["ux", "Solo si el proyecto tiene interfaz"],
]

const after = [
  ["checks", "Build, test y lint del perfil. Espera a que terminen los tres."],
  ["review", "Revisor del diff. No mira el backlog."],
]

export default function Page() {
  return (
    <main>
      <p className="nav"><Link href="/langgraph">Nodos, aristas y estado en LangGraph</Link></p>
      <h1>Cómo corre una tarea, y dónde entra el PO</h1>
      <p className="lead">
        El recorrido de la izquierda es el grafo de la tarea. El PO no se inserta entre el plan y el
        código: corre al anotar el backlog y consulta el índice y la solicitud antes de dejar la nota abierta.
      </p>
      <ul className="legend" aria-label="Colores">
        <li><i className="swatch" style={{ borderColor: "#a8a29e", background: "#fff" }} /> paso del grafo</li>
        <li><i className="swatch" style={{ borderColor: "#d97706", background: "#fffbeb" }} /> decisión</li>
        <li><i className="swatch" style={{ borderColor: "#2563eb", background: "#eff6ff" }} /> Lucene, ya existe</li>
        <li><i className="swatch" style={{ borderColor: "#ea580c", background: "#fff7ed" }} /> backlog, ya existe</li>
        <li><i className="swatch" style={{ borderColor: "#0f766e", background: "#f0fdfa" }} /> PO, propuesto</li>
        <li><i className="swatch" style={{ borderColor: "#6d28d9", background: "#f5f3ff" }} /> persona</li>
      </ul>
      <div className="flow">
        <section className="col" aria-label="Flujo de la tarea">
          <h2>1. La tarea</h2>
          <Node tone="end" title="Inicio" text="orq run de una tarea pending" />
          <Down>entra al grafo</Down>
          {spine.map(([title, text]) => (
            <div key={title}>
              <Node title={title} text={text} />
              <Down />
            </div>
          ))}
          <Node tone="decision" kicker="decisión" title="triage" text="En full anota preguntas, decisiones y críticos en el backlog." />
          <Down>se abre en dos</Down>
          <div className="fork">
            <Node tone="end" kicker="verify" title="finalize" text="Solo deja la propuesta. No escribe código. Fin." />
            <Node tone="decision" kicker="supervised y full" title="gate plan" text="Supervised espera. Full sigue si no hay crítico. Un revise vuelve a plan." />
          </div>
          <Down>si el plan sigue</Down>
          <Node title="isolate" text="Un worktree por tarea. Por eso dos tareas pueden escribir a la vez sin pisarse." />
          <Down>hoy el implementador y el resto van en fila. Lo de abajo es el cambio.</Down>
          <Node title="implement" text="Primero el implementador, solo en archivos de código." />
          <Down>el orquestador lanza a la vez, según la zona del plan. El implementador no los crea.</Down>
          <div className="fork three">
            <Node tone="po" kicker="en paralelo" title="tester" text="Solo pruebas." />
            <Node tone="po" kicker="en paralelo" title="e2e" text="Solo extremo a extremo." />
            <Node tone="po" kicker="en paralelo" title="devops" text="Solo infraestructura." />
          </div>
          <Down>siguen cuando los tres terminan</Down>
          {after.map(([title, text]) => (
            <div key={title}>
              <Node title={title} text={text} />
              <Down />
            </div>
          ))}
          <Node tone="decision" kicker="decisión" title="gate cierre" text="Full cierra solo si la revisión está en verde." />
          <Down>si no cierra: defer o una persona, y eso también va al backlog</Down>
          <Node title="finalize" text="Commit. Las derivadas que no se pisan y no necesitan este commit salen a la vez. Las que dependen de él esperan." />
          <Down />
          <Node tone="end" title="Fin de la tarea" />
        </section>
        <section className="col" aria-label="Flujo del backlog y del PO">
          <h2>2. Después, al lado</h2>
          <Node tone="lucene" kicker="ya existe" title="Lucene" text="Índice de specs, requerimientos y fuente de verdad del perfil. Uno por proyecto.">
            <ul>
              <li>Durante la tarea pega trozos en el prompt.</li>
              <li>No indexa código ni el backlog.</li>
            </ul>
          </Node>
          <Down>el PO consulta este índice</Down>
          <Node tone="backlog" kicker="ya existe" title="Backlog abierto" text="Lo escriben triage, defer, finalize y los fallos.">
            <ul>
              <li>question, decision, followup, deferred, critical</li>
            </ul>
          </Node>
          <Down>un elemento abierto</Down>
          <Node tone="po" kicker="antes de dejarlo abierto" title="PO" text="Consulta Lucene y la solicitud que se ingresó. No lo consulta la cascada para seguir.">
            <ul>
              <li>Vigente: queda abierto.</li>
              <li>La fuente ya lo responde: se cierra con esa nota.</li>
              <li>Sin respaldo en lo declarado: se cierra con esa nota.</li>
              <li>Un crítico, un aplazamiento o un fallo queda abierto.</li>
              <li>No frena implement, checks ni review.</li>
            </ul>
          </Node>
          <Down>lo que queda abierto lo mueve una persona.</Down>
          <Node tone="person" kicker="persona" title="promote o resolve" text="Hoy lo hace una persona. promote crea otra tarea. resolve cierra el elemento." />
        </section>
      </div>
    </main>
  )
}
