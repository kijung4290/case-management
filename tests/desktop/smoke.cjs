const assert = require('node:assert/strict')
const { spawn } = require('node:child_process')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')

const root = path.resolve(__dirname, '..', '..')
const exe = path.join(root, 'dist', 'win-unpacked', '사례 맥락 기록실.exe')

if (!fs.existsSync(exe)) {
  console.error('패키지된 실행 파일이 없습니다:', exe)
  process.exit(1)
}

const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'case-smoke-'))
const dataDir = path.join(tempRoot, 'data')
const outPath = path.join(tempRoot, 'smoke.json')

const child = spawn(exe, [], {
  env: {
    ...process.env,
    CASE_MANAGEMENT_DATA_DIR: dataDir,
    CASE_SMOKE_OUT: outPath,
    CASE_DISABLE_UPDATER: '1',
  },
  windowsHide: true,
  stdio: 'inherit',
})

const timer = setTimeout(() => {
  console.error('스모크 테스트 시간 초과 (60초)')
  try {
    child.kill('SIGKILL')
  } catch {
    // ignore
  }
  process.exit(1)
}, 60000)

child.on('exit', code => {
  clearTimeout(timer)
  try {
    assert.equal(code, 0, `앱이 비정상 종료되었습니다 (code=${code})`)
    assert.ok(fs.existsSync(outPath), '스모크 결과 파일이 생성되지 않았습니다.')
    const result = JSON.parse(fs.readFileSync(outPath, 'utf8'))
    assert.equal(result.ok, true, `스모크 테스트 실패: ${result.error || '알 수 없음'}`)
    assert.equal(result.hasRoot, true, 'Streamlit 화면 루트가 렌더링되지 않았습니다.')
    assert.ok(fs.existsSync(path.join(dataDir, '대상자')), '대상자 데이터 폴더가 자동 생성되지 않았습니다.')
    console.log('스모크 테스트 통과:', JSON.stringify(result))
  } catch (err) {
    console.error(err)
    process.exit(1)
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true })
  }
})
