import { spawn, spawnSync } from 'node:child_process'
import { existsSync, mkdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import path from 'node:path'

const frontend = fileURLToPath(new URL('../', import.meta.url))
const backend = path.resolve(frontend, '../backend')
const tools = path.join(backend, '.tools')
const localTemp = path.join(tools, 'tmp')
mkdirSync(localTemp, { recursive: true })
const env = {
  ...process.env,
  FILEMASTER_WORK_DIR: process.env.FILEMASTER_WORK_DIR ?? path.join(backend, '.e2e-data'),
  PLAYWRIGHT_BROWSERS_PATH: process.env.PLAYWRIGHT_BROWSERS_PATH ?? path.join(frontend, '.playwright-browsers'),
  TEMP: localTemp,
  TMP: localTemp,
}
const ffmpeg = path.join(tools, 'bin', 'ffmpeg.exe')
const ffprobe = path.join(tools, 'bin', 'ffprobe.exe')
if (existsSync(ffmpeg)) env.FILEMASTER_FFMPEG_PATH ??= ffmpeg
if (existsSync(ffprobe)) env.FILEMASTER_FFPROBE_PATH ??= ffprobe

const build = spawnSync(process.execPath, ['scripts/build.mjs'], { cwd: frontend, env, stdio: 'inherit' })
if (build.status !== 0) process.exit(build.status ?? 1)

const backendPython = path.join(backend, '.venv', process.platform === 'win32' ? path.join('Scripts', 'python.exe') : path.join('bin', 'python'))
const cli = path.join(frontend, 'node_modules', '@playwright', 'test', 'cli.js')
const servers = [
  spawn(backendPython, ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000'], { cwd: backend, env, stdio: 'inherit' }),
  spawn(process.execPath, ['scripts/preview.mjs'], { cwd: frontend, env, stdio: 'inherit' }),
]

async function waitFor(url, child) {
  const until = Date.now() + 60_000
  while (Date.now() < until) {
    if (child.exitCode !== null) throw new Error(`Server exited before becoming ready: ${url}`)
    try {
      const response = await fetch(url)
      if (response.ok) return
    } catch { /* retry until the server starts */ }
    await new Promise((resolve) => setTimeout(resolve, 250))
  }
  throw new Error(`Server did not become ready: ${url}`)
}

let status = 1
try {
  await Promise.all([waitFor('http://127.0.0.1:8000/api/health', servers[0]), waitFor('http://127.0.0.1:4173/', servers[1])])
  const run = spawnSync(process.execPath, [cli, 'test', ...process.argv.slice(2)], { cwd: frontend, env, stdio: 'inherit' })
  status = run.status ?? 1
} catch (error) {
  process.stderr.write(`${error instanceof Error ? error.message : String(error)}\n`)
} finally {
  for (const server of servers) if (server.exitCode === null) server.kill('SIGTERM')
  await Promise.all(servers.map((server) => server.exitCode !== null ? Promise.resolve() : new Promise((resolve) => {
    const timeout = setTimeout(() => { server.kill('SIGKILL'); resolve() }, 5000)
    server.once('exit', () => { clearTimeout(timeout); resolve() })
  })))
}
process.exit(status)
