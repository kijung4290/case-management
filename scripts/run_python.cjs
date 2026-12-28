const { spawnSync } = require('node:child_process')

function findPython() {
  const candidates =
    process.platform === 'win32'
      ? [
          { cmd: 'python', prefix: [] },
          { cmd: 'py', prefix: ['-3'] },
        ]
      : [
          { cmd: 'python3', prefix: [] },
          { cmd: 'python', prefix: [] },
        ]

  for (const item of candidates) {
    const probe = spawnSync(item.cmd, [...item.prefix, '-c', 'import sys; print(sys.executable)'], {
      stdio: 'ignore',
      windowsHide: true,
    })
    if (probe.status === 0) return item
  }
  throw new Error('실행 가능한 Python 3을 찾을 수 없습니다.')
}

const { cmd, prefix } = findPython()
const args = [...prefix, ...process.argv.slice(2)]
const result = spawnSync(cmd, args, { stdio: 'inherit' })
process.exit(result.status === null ? 1 : result.status)
