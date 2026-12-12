import { spawn, spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { copyFileSync, existsSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { createServer as createTcpServer } from 'node:net'
import { homedir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const appDir = path.dirname(fileURLToPath(import.meta.url))
const projectDir = path.dirname(appDir)
const backendDir = path.join(projectDir, 'backend')
const venvDir = path.join(backendDir, '.venv')
const requirementsPath = path.join(backendDir, 'requirements.txt')
const backendEnvPath = path.join(backendDir, '.env')
const windows = process.platform === 'win32'
const venvPython = path.join(venvDir, windows ? 'Scripts/python.exe' : 'bin/python')
let backendProcess
let viteServer
let backendPort
let stopping = false

function check(command, args) {
  const result = spawnSync(command, args, { encoding: 'utf8', windowsHide: true })
  if (result.error || result.status !== 0) return null
  return `${result.stdout || ''}${result.stderr || ''}`.trim()
}

function pythonCandidates() {
  const candidates = []
  if (process.env.PYTHON_EXECUTABLE) candidates.push({ command: process.env.PYTHON_EXECUTABLE, prefix: [] })
  if (windows) candidates.push({ command: 'py', prefix: ['-3'] })
  candidates.push({ command: 'python', prefix: [] }, { command: 'python3', prefix: [] })
  if (windows) {
    const roots = [path.join(homedir(), 'AppData', 'Local', 'Programs', 'Python'), 'C:\\Program Files', 'C:\\']
    for (const root of roots) {
      if (!existsSync(root)) continue
      for (const name of readdirSync(root).filter(name => /^Python3\d+$/i.test(name)).sort().reverse()) {
        const executable = path.join(root, name, 'python.exe')
        if (existsSync(executable)) candidates.push({ command: executable, prefix: [] })
      }
    }
  }
  return candidates
}

function findPython() {
  for (const candidate of pythonCandidates()) {
    const version = check(candidate.command, [...candidate.prefix, '--version'])
    if (!version) continue
    const match = version.match(/Python\s+(\d+)\.(\d+)/)
    if (match && (Number(match[1]) > 3 || (Number(match[1]) === 3 && Number(match[2]) >= 10))) {
      return { ...candidate, version }
    }
  }
  throw new Error('Python 3.10+ was not found. Install Python or set PYTHON_EXECUTABLE to its full path.')
}

function runSetup(command, args, label) {
  console.log(`\n${label}`)
  const result = spawnSync(command, args, { cwd: projectDir, stdio: 'inherit', windowsHide: true })
  if (result.error) throw result.error
  if (result.status !== 0) throw new Error(`${label} failed with exit code ${result.status}`)
}

function ensureBackendDependencies() {
  if (!existsSync(backendEnvPath)) copyFileSync(path.join(backendDir, '.env.example'), backendEnvPath)
  if (!existsSync(venvPython)) {
    const python = findPython()
    console.log(`Using ${python.version}`)
    runSetup(python.command, [...python.prefix, '-m', 'venv', venvDir], 'Creating backend virtual environment')
  }
  const requirementsHash = createHash('sha256').update(readFileSync(requirementsPath)).digest('hex')
  const markerPath = path.join(venvDir, '.requirements.sha256')
  const installedHash = existsSync(markerPath) ? readFileSync(markerPath, 'utf8').trim() : ''
  if (requirementsHash !== installedHash) {
    runSetup(venvPython, ['-m', 'pip', 'install', '-r', requirementsPath], 'Installing backend dependencies (first run may take a while)')
    writeFileSync(markerPath, requirementsHash)
  }
  if (!existsSync(path.join(appDir, 'package.json'))) throw new Error('Frontend package.json is missing.')
}

function stop(code = 0) {
  if (stopping) return
  stopping = true
  if (backendProcess && backendProcess.exitCode === null) backendProcess.kill()
  if (viteServer) void viteServer.close()
  process.exitCode = code
}

async function waitForReady() {
  const deadline = Date.now() + 15 * 60 * 1000
  let lastLog = 0
  while (Date.now() < deadline) {
    if (backendProcess.exitCode !== null) throw new Error(`Backend exited during startup (${backendProcess.exitCode})`)
    try {
      const response = await fetch(`http://127.0.0.1:${backendPort}/health`, { signal: AbortSignal.timeout(3000) })
      const health = await response.json()
      if (health.monitorReady) return
      if (health.status === 'stopped' && health.error) throw new Error(`Backend stopped: ${health.error}`)
    } catch (error) {
      if (error instanceof Error && error.message.startsWith('Backend stopped:')) throw error
    }
    if (Date.now() - lastLog > 15000) {
      console.log('Waiting for Drive video download and the first analyzed frame...')
      lastLog = Date.now()
    }
    await new Promise(resolve => setTimeout(resolve, 1000))
  }
  throw new Error('Backend did not become ready within 15 minutes. Check the backend log and Drive sharing settings.')
}

function findFreePort() {
  return new Promise((resolve, reject) => {
    const probe = createTcpServer()
    probe.once('error', reject)
    probe.listen(0, '127.0.0.1', () => {
      const address = probe.address()
      if (!address || typeof address === 'string') return reject(new Error('Could not allocate a local backend port'))
      probe.close(error => error ? reject(error) : resolve(address.port))
    })
  })
}

try {
  ensureBackendDependencies()
  backendPort = await findFreePort()
  const backendUrl = `http://127.0.0.1:${backendPort}`
  backendProcess = spawn(venvPython, ['-m', 'uvicorn', 'monitor:app', '--host', '127.0.0.1', '--port', String(backendPort)], {
    cwd: backendDir,
    env: { ...process.env, PYTHONUNBUFFERED: '1' },
    stdio: 'inherit',
    windowsHide: true,
  })
  backendProcess.on('error', error => { console.error('Backend launch failed:', error); stop(1) })
  await waitForReady()

  const { createServer } = await import('vite')
  const viteEnv = [['VITE_BACKEND_URL', process.env.VITE_BACKEND_URL]]
  process.env.VITE_BACKEND_URL = backendUrl
  viteServer = await createServer({
    configFile: path.join(appDir, 'vite.config.ts'),
    mode: 'development',
    server: { host: '127.0.0.1' },
  })
  for (const [key, value] of viteEnv) {
    if (value === undefined) delete process.env[key]
    else process.env[key] = value
  }
  await viteServer.listen()
  process.on('SIGINT', () => stop(0))
  process.on('SIGTERM', () => stop(0))
  const appUrl = viteServer.resolvedUrls?.local?.[0] || 'http://127.0.0.1:5173/'
  console.log(`\nPasishte local stack is ready: ${appUrl}`)
  viteServer.printUrls()
  await new Promise(resolve => backendProcess.once('exit', code => resolve({ name: 'backend', code }))).then(({ name, code }) => {
    if (!stopping) {
      console.error(`${name} stopped (${code ?? 'no exit code'}); stopping the other process.`)
      stop(code || 1)
    }
  })
} catch (error) {
  console.error(`\nCould not start the full test stack: ${error instanceof Error ? error.message : error}`)
  stop(1)
}
