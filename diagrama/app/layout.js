import "./globals.css"

export const metadata = {
  title: "Diagramas del orquestador",
  description: "Flujo de una tarea, el PO, y el grafo de LangGraph",
}

export default function RootLayout({ children }) {
  return (
    <html lang="es">
      <body>{children}</body>
    </html>
  )
}
