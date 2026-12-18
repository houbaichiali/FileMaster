import { preview } from 'vite'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../', import.meta.url))
const backend = process.env.VITE_BACKEND_URL ?? 'http://127.0.0.1:8000'
const server = await preview({
  configFile: false,
  root,
  preview: {
    host: '127.0.0.1',
    port: 4173,
    proxy: { '/api': { target: backend, changeOrigin: true } },
  },
})

let closing = false
function close() {
  if (closing) return
  closing = true
  server.httpServer.close(() => process.exit(0))
}
process.once('SIGINT', close)
process.once('SIGTERM', close)
