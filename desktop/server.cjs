const { spawn, execFileSync } = require('node:child_process')
const fs = require('node:fs')
const http = require('node:http')
const net = require('node:net')
const path = require('node:path')

function findFreePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer()
    srv.unref()
    srv.on('error', reject)
    srv.listen(0, '127.0.0.1', () => {
      const address = srv.address()
      const port = typeof address === 'object' && address ? address.port : 0
      srv.close(() => resolve(port))
    })
  })
}

function resolvePython(packaged, projectRoot, resourcesPath) {
  if (packaged) {
    const exe = path.join(resourcesPath, 'python', 'python.exe')
    if (!fs.existsSync(exe)) {
      throw new Error('내장 Python 실행 파일을 찾을 수 없습니다: ' + exe)
    }
    return { command: exe, prefixArgs: ['-I'] }
  }
  const venv = path.join(projectRoot, '.venv', 'Scripts', 'python.exe')
  if (fs.existsSync(venv)) {
    return { command: venv, prefixArgs: [] }
  }
  if (process.platform === 'win32') {
    return { command: 'py', prefixArgs: ['-3'] }
  }
  return { command: 'python3', prefixArgs: [] }
}

function checkHealth(port) {
  return new Promise(resolve => {
    const req = http.get(
      { host: '127.0.0.1', port, path: '/_stcore/health', timeout: 1500 },
      res => {
        res.resume()
        resolve(res.statusCode === 200)
      }
    )
    req.on('error', () => resolve(false))
    req.on('timeout', () => {
      req.destroy()
      resolve(false)
    })
  })
}

function waitForReady(port, child, getLogs, timeoutMs = 45000) {
  const deadline = Date.now() + timeoutMs
  return new Promise((resolve, reject) => {
    let settled = false
    const done = (fn, value) => {
      if (settled) return
      settled = true
      clearInterval(timer)
      fn(value)
    }
    child.once('exit', (code, signal) => {
      const tail = getLogs().slice(-12).join('\n')
      done(
        reject,
        new Error(
          `사례 맥락 기록실 엔진이 시작 중 종료되었습니다 (code=${code}, signal=${signal}).\n${tail}`
        )
      )
    })
    child.once('error', err => {
      done(reject, new Error('Python 실행에 실패했습니다: ' + err.message))
    })
    const timer = setInterval(async () => {
      if (Date.now() > deadline) {
        const tail = getLogs().slice(-12).join('\n')
        done(reject, new Error('로컬 서버 응답 시간이 초과되었습니다.\n' + tail))
        return
      }
      if (await checkHealth(port)) {
        done(resolve, true)
      }
    }, 250)
  })
}

async function startServer({ packaged, projectRoot, resourcesPath, dataDir }) {
  const port = await findFreePort()
  const appRoot = packaged ? path.join(resourcesPath, 'app') : projectRoot
  const appPy = path.join(appRoot, 'app.py')
  if (!fs.existsSync(appPy)) {
    throw new Error('앱 실행 파일(app.py)을 찾을 수 없습니다: ' + appPy)
  }
  const { command, prefixArgs } = resolvePython(packaged, projectRoot, resourcesPath)

  const env = { ...process.env }
  env.PYTHONUTF8 = '1'
  env.PYTHONNOUSERSITE = '1'
  env.STREAMLIT_SERVER_HEADLESS = 'true'
  env.STREAMLIT_BROWSER_GATHER_USAGE_STATS = 'false'
  env.STREAMLIT_GLOBAL_DEVELOPMENT_MODE = 'false'
  if (dataDir) {
    env.CASE_MANAGEMENT_DATA_DIR = dataDir
  }
  if (packaged) {
    delete env.PYTHONPATH
  }

  const args = [
    ...prefixArgs,
    '-m',
    'streamlit',
    'run',
    appPy,
    '--server.address=127.0.0.1',
    `--server.port=${port}`,
    '--server.headless=true',
    '--browser.serverAddress=127.0.0.1',
    '--browser.gatherUsageStats=false',
    '--global.developmentMode=false',
    '--server.fileWatcherType=none',
  ]

  const logs = []
  const pushLog = chunk => {
    const lines = String(chunk).split(/\r?\n/).filter(Boolean)
    logs.push(...lines)
    if (logs.length > 80) logs.splice(0, logs.length - 80)
  }

  const child = spawn(command, args, {
    cwd: appRoot,
    env,
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe'],
  })
  child.stdout.on('data', pushLog)
  child.stderr.on('data', pushLog)

  const stop = () => {
    if (!child || child.exitCode !== null || child.killed) return
    if (process.platform === 'win32' && child.pid) {
      try {
        execFileSync('taskkill', ['/pid', String(child.pid), '/T', '/F'], {
          stdio: 'ignore',
          windowsHide: true,
        })
        return
      } catch {
        // fallback below
      }
    }
    try {
      child.kill('SIGTERM')
    } catch {
      // ignore
    }
  }

  try {
    await waitForReady(port, child, () => logs)
  } catch (err) {
    stop()
    throw err
  }

  return {
    port,
    url: `http://127.0.0.1:${port}`,
    pid: child.pid,
    stop,
    getLogs: () => logs.slice(),
  }
}

module.exports = { findFreePort, resolvePython, startServer }
