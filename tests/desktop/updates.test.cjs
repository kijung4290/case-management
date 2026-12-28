const test = require('node:test')
const assert = require('node:assert/strict')
const EventEmitter = require('node:events')
const path = require('node:path')
const { createUpdater } = require('../../desktop/updates.cjs')
const { findFreePort, resolvePython } = require('../../desktop/server.cjs')
const { nextVersion } = require('../../scripts/version.cjs')

class FakeAutoUpdater extends EventEmitter {
  constructor() {
    super()
    this.checked = 0
    this.installed = false
  }
  async checkForUpdates() {
    this.checked++
  }
  quitAndInstall() {
    this.installed = true
  }
}

test('createUpdater는 개발 모드에서 안전하게 동작한다', () => {
  const manager = createUpdater(null, () => {})
  assert.equal(manager.current().state, 'dev')
  assert.equal(manager.installNow(), false)
  assert.equal(manager.check(true).state, 'dev')
})

test('createUpdater는 업데이트 확인·다운로드·완료·재시작 설치 흐름을 처리한다', async () => {
  const fake = new FakeAutoUpdater()
  const events = []
  const manager = createUpdater(fake, state => events.push(state))

  assert.equal(fake.autoDownload, true)
  assert.equal(fake.autoInstallOnAppQuit, true)
  assert.equal(fake.allowDowngrade, false)
  assert.equal(fake.allowPrerelease, false)

  manager.check(true)
  assert.equal(fake.checked, 1)
  assert.equal(manager.current().state, 'checking')

  fake.emit('update-available', { version: '1.0.1' })
  assert.equal(manager.current().state, 'downloading')
  assert.equal(manager.current().version, '1.0.1')

  fake.emit('download-progress', { percent: 54.9 })
  assert.match(manager.current().message, /54%/)

  fake.emit('update-downloaded', { version: '1.0.1' })
  assert.equal(manager.current().state, 'ready')
  assert.equal(events.at(-1).wasManual, true)

  assert.equal(manager.installNow(), true)
  assert.equal(fake.installed, true)
})

test('nextVersion은 기존 태그와 최소 버전을 비교해 다음 버전을 계산한다', () => {
  assert.equal(nextVersion('1.0.0', []), '1.0.0')
  assert.equal(nextVersion('1.0.0', ['v1.0.0']), '1.0.1')
  assert.equal(nextVersion('1.0.0', ['v1.0.0', 'v1.0.9', 'v1.0.2']), '1.0.10')
  assert.equal(nextVersion('1.2.0', ['v1.0.9']), '1.2.0')
})

test('findFreePort는 사용 가능한 로컬 포트를 반환한다', async () => {
  const port = await findFreePort()
  assert.equal(typeof port, 'number')
  assert.ok(port > 1024 && port < 65536)
})

test('resolvePython은 개발 모드에서 Python 실행기를 결정한다', () => {
  const resolved = resolvePython(false, path.resolve(__dirname, '..', '..'), '')
  assert.ok(resolved.command)
})
