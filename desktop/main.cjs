const { app, BrowserWindow, Menu, dialog, shell } = require('electron')
const fs = require('node:fs')
const path = require('node:path')
const { startServer } = require('./server.cjs')
const { createUpdater } = require('./updates.cjs')

const APP_ID = 'com.kijung4290.casemanagement'
const APP_TITLE = '사례 맥락 기록실'
const REPO_URL = 'https://github.com/kijung4290/case-management'

let win = null
let server = null
let updater = null
let quitting = false
let notifiedReadyVersion = null

function resolveDataDir() {
  if (process.env.CASE_MANAGEMENT_DATA_DIR && process.env.CASE_MANAGEMENT_DATA_DIR.trim()) {
    return path.resolve(process.env.CASE_MANAGEMENT_DATA_DIR.trim())
  }
  if (app.isPackaged) {
    const base = process.env.LOCALAPPDATA || app.getPath('userData')
    return path.join(base, 'CaseManagement')
  }
  return path.resolve(__dirname, '..')
}

function ensureDataDir(dataDir) {
  fs.mkdirSync(path.join(dataDir, '대상자'), { recursive: true })
}

function updateWindowTitle(updateState) {
  if (!win || win.isDestroyed()) return
  const base = `${APP_TITLE} v${app.getVersion()}`
  if (updateState && ['downloading', 'ready'].includes(updateState.state)) {
    win.setTitle(`${base} — ${updateState.message}`)
  } else {
    win.setTitle(base)
  }
}

function buildMenu(dataDir) {
  const status = updater ? updater.current() : { state: 'dev', message: '개발 모드' }
  const canInstall = status.state === 'ready'
  const template = [
    {
      label: '파일',
      submenu: [
        {
          label: '데이터 폴더 열기 (대상자 자료)',
          click: () => {
            ensureDataDir(dataDir)
            shell.openPath(dataDir)
          },
        },
        {
          label: '외부 AI 키 설정 (.env) 열기',
          click: () => {
            ensureDataDir(dataDir)
            const envPath = path.join(dataDir, '.env')
            if (!fs.existsSync(envPath)) {
              const exampleSrc = app.isPackaged
                ? path.join(process.resourcesPath, 'app', '.env.example')
                : path.join(__dirname, '..', '.env.example')
              const initial = fs.existsSync(exampleSrc)
                ? fs.readFileSync(exampleSrc, 'utf8')
                : 'GEMINI_API_KEY=\nOPENAI_API_KEY=\n'
              fs.writeFileSync(envPath, initial, 'utf8')
            }
            shell.openPath(envPath)
          },
        },
        { type: 'separator' },
        {
          label: '화면 새로고침',
          accelerator: 'CmdOrCtrl+R',
          click: () => {
            if (win && !win.isDestroyed()) win.webContents.reload()
          },
        },
        {
          label: '기본 브라우저에서 열기',
          enabled: Boolean(server && server.url),
          click: () => {
            if (server && server.url) shell.openExternal(server.url)
          },
        },
        { type: 'separator' },
        { role: 'quit', label: '종료' },
      ],
    },
    {
      label: '편집',
      submenu: [
        { role: 'undo', label: '실행 취소' },
        { role: 'redo', label: '다시 실행' },
        { type: 'separator' },
        { role: 'cut', label: '잘라내기' },
        { role: 'copy', label: '복사' },
        { role: 'paste', label: '붙여넣기' },
        { role: 'selectAll', label: '모두 선택' },
      ],
    },
    {
      label: '보기',
      submenu: [
        { role: 'zoomIn', label: '확대' },
        { role: 'zoomOut', label: '축소' },
        { role: 'resetZoom', label: '원래 크기' },
        { type: 'separator' },
        { role: 'togglefullscreen', label: '전체 화면' },
      ],
    },
    {
      label: '업데이트',
      submenu: [
        {
          label: `상태: ${status.message}`,
          enabled: false,
        },
        {
          label: '지금 업데이트 확인',
          enabled: app.isPackaged && !['checking', 'downloading'].includes(status.state),
          click: () => updater && updater.check(true),
        },
        {
          label: '지금 재시작하여 업데이트 설치',
          enabled: canInstall,
          click: () => {
            if (server) server.stop()
            if (updater) updater.installNow()
          },
        },
        { type: 'separator' },
        {
          label: 'GitHub 릴리스 페이지 열기',
          click: () => shell.openExternal(REPO_URL + '/releases'),
        },
        {
          label: `프로그램 정보 (v${app.getVersion()})`,
          click: () => {
            dialog.showMessageBox(win, {
              type: 'info',
              title: APP_TITLE,
              message: `${APP_TITLE} v${app.getVersion()}`,
              detail:
                `로컬 사례관리 누적 맥락 기록실\n` +
                `자료 저장 위치: ${path.join(dataDir, '대상자')}\n` +
                `저장소: ${REPO_URL}`,
            })
          },
        },
      ],
    },
  ]
  Menu.setApplicationMenu(Menu.buildFromTemplate(template))
}

function handleUpdateState(state, dataDir) {
  updateWindowTitle(state)
  buildMenu(dataDir)
  if (!win || win.isDestroyed()) return

  if (state.state === 'ready' && state.version && notifiedReadyVersion !== state.version) {
    notifiedReadyVersion = state.version
    dialog
      .showMessageBox(win, {
        type: 'info',
        title: '새 버전 준비 완료',
        message: `${APP_TITLE} v${state.version} 업데이트를 내려받았습니다.`,
        detail: '지금 재시작해 바로 적용하거나, 작업을 마친 뒤 앱을 닫을 때 자동으로 설치할 수 있습니다.',
        buttons: ['지금 재시작하여 설치', '나중에 (종료 시 자동 설치)'],
        defaultId: 0,
        cancelId: 1,
      })
      .then(({ response }) => {
        if (response === 0) {
          if (server) server.stop()
          updater.installNow()
        }
      })
      .catch(() => {})
    return
  }

  if (state.wasManual) {
    if (state.state === 'latest') {
      dialog.showMessageBox(win, {
        type: 'info',
        title: '업데이트 확인',
        message: `현재 최신 버전(v${app.getVersion()})을 사용 중입니다.`,
      })
    } else if (state.state === 'error') {
      dialog.showMessageBox(win, {
        type: 'warning',
        title: '업데이트 확인 실패',
        message: '업데이트 서버에 연결하지 못했습니다.',
        detail: '인터넷 연결을 확인한 뒤 다시 시도해 주세요.',
      })
    }
  }
}

async function runSmokeCheck(started) {
  const outPath = process.env.CASE_SMOKE_OUT
  if (!outPath) return
  try {
    await new Promise(resolve => setTimeout(resolve, 2500))
    const title = await win.webContents.executeJavaScript('document.title')
    const hasRoot = await win.webContents.executeJavaScript(
      'Boolean(document.querySelector("#root") || document.body.innerText.length > 0)'
    )
    fs.mkdirSync(path.dirname(outPath), { recursive: true })
    fs.writeFileSync(
      outPath,
      JSON.stringify(
        {
          ok: true,
          version: app.getVersion(),
          port: started.port,
          title,
          hasRoot,
        },
        null,
        2
      ),
      'utf8'
    )
    app.quit()
  } catch (err) {
    fs.mkdirSync(path.dirname(outPath), { recursive: true })
    fs.writeFileSync(
      outPath,
      JSON.stringify({ ok: false, error: err.message }, null, 2),
      'utf8'
    )
    app.exit(1)
  }
}

async function start() {
  app.setAppUserModelId(APP_ID)
  const dataDir = resolveDataDir()
  ensureDataDir(dataDir)

  const iconPath = path.join(__dirname, 'icon.ico')
  win = new BrowserWindow({
    title: `${APP_TITLE} v${app.getVersion()}`,
    width: 1320,
    height: 860,
    minWidth: 960,
    minHeight: 660,
    show: false,
    backgroundColor: '#f7faf8',
    icon: fs.existsSync(iconPath) ? iconPath : undefined,
    webPreferences: {
      sandbox: true,
      nodeIntegration: false,
      contextIsolation: true,
      webSecurity: true,
      spellcheck: false,
      devTools: !app.isPackaged,
    },
  })

  win.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//i.test(url)) {
      shell.openExternal(url)
    }
    return { action: 'deny' }
  })

  win.webContents.on('will-navigate', (event, targetUrl) => {
    if (server && targetUrl.startsWith(server.url)) return
    event.preventDefault()
    if (/^https?:\/\//i.test(targetUrl)) {
      shell.openExternal(targetUrl)
    }
  })

  win.webContents.session.setPermissionRequestHandler((_wc, _permission, callback) => callback(false))

  const disableUpdater = process.env.CASE_DISABLE_UPDATER === '1'
  updater = createUpdater(
    app.isPackaged && !disableUpdater ? require('electron-updater').autoUpdater : null,
    state => handleUpdateState(state, dataDir)
  )
  buildMenu(dataDir)

  win.once('ready-to-show', () => {
    if (process.env.CASE_SMOKE_OUT) return
    win.show()
  })
  await win.loadFile(path.join(__dirname, 'loading.html'))

  try {
    server = await startServer({
      packaged: app.isPackaged,
      projectRoot: path.resolve(__dirname, '..'),
      resourcesPath: process.resourcesPath,
      dataDir,
    })
  } catch (err) {
    if (process.env.CASE_SMOKE_OUT) {
      fs.mkdirSync(path.dirname(process.env.CASE_SMOKE_OUT), { recursive: true })
      fs.writeFileSync(
        process.env.CASE_SMOKE_OUT,
        JSON.stringify({ ok: false, error: err.message }, null, 2),
        'utf8'
      )
      app.exit(1)
      return
    }
    dialog.showErrorBox(APP_TITLE, err.message)
    app.exit(1)
    return
  }

  buildMenu(dataDir)
  await win.loadURL(server.url)

  if (process.env.CASE_SMOKE_OUT) {
    runSmokeCheck(server)
    return
  }

  if (app.isPackaged && !disableUpdater) {
    setTimeout(() => updater.check(false), 5000).unref()
    setInterval(() => updater.check(false), 6 * 60 * 60 * 1000).unref()
  }
}

if (!app.requestSingleInstanceLock()) {
  app.quit()
} else {
  app.on('second-instance', () => {
    if (!win || win.isDestroyed()) return
    if (win.isMinimized()) win.restore()
    win.focus()
  })
  app.on('before-quit', () => {
    quitting = true
    if (server) server.stop()
  })
  app.on('window-all-closed', () => {
    if (!quitting && server) server.stop()
    app.quit()
  })
  app.whenReady().then(start)
}
