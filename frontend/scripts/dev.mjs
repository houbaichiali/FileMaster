import { createServer } from 'vite'
import react from '@vitejs/plugin-react'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../', import.meta.url))
const backend = process.env.VITE_BACKEND_URL ?? 'http://127.0.0.1:8000'
const server = await createServer({
  configFile: false,
  root,
  plugins: [react()],
  server: { host: '127.0.0.1', port: 5173, proxy: { '/api': { target: backend, changeOrigin: true } } },
})
await server.listen()
server.printUrls()
for (const signal of ['SIGINT', 'SIGTERM']) process.once(signal, () => void server.close().then(() => process.exit(0)))
