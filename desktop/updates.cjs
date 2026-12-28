// 설치본은 시작 시와 이후 6시간마다 공개 정식 릴리스를 확인하고 자동 내려받는다.
function createUpdater(updater, onChange) {
  let state = updater
    ? { state: 'idle', message: '업데이트 확인', version: null, manual: false }
    : { state: 'dev', message: '개발 모드', version: null, manual: false }

  const current = () => ({ ...state })
  const notify = (next, message, extra = {}) => {
    const manual = state.manual
    state = { ...state, state: next, message, ...extra }
    if (['latest', 'ready', 'error'].includes(next)) {
      state.manual = false
    }
    if (typeof onChange === 'function') {
      onChange({ ...state, wasManual: manual })
    }
  }

  const failed = () => notify('error', '업데이트 확인 실패 · 다시 시도')

  const check = (manual = false) => {
    if (!updater) return current()
    if (['checking', 'downloading', 'ready'].includes(state.state)) {
      if (manual && typeof onChange === 'function') {
        onChange({ ...state, wasManual: true })
      }
      return current()
    }
    state.manual = Boolean(manual)
    notify('checking', '업데이트 확인 중…')
    Promise.resolve(updater.checkForUpdates()).catch(failed)
    return current()
  }

  const installNow = () => {
    if (!updater || state.state !== 'ready') return false
    updater.quitAndInstall(false, true)
    return true
  }

  if (updater) {
    updater.autoDownload = true
    updater.autoInstallOnAppQuit = true
    updater.allowDowngrade = false
    updater.allowPrerelease = false
    updater.logger = null
    updater.on('update-not-available', () => notify('latest', '최신 버전입니다'))
    updater.on('update-available', info =>
      notify('downloading', 'v' + info.version + ' 내려받는 중…', { version: info.version })
    )
    updater.on('download-progress', info =>
      notify('downloading', '업데이트 ' + Math.floor(info.percent || 0) + '%')
    )
    updater.on('update-downloaded', info =>
      notify('ready', 'v' + info.version + ' 설치 준비 완료 (종료 시 자동 적용)', { version: info.version })
    )
    updater.on('error', failed)
  }

  return { check, installNow, current }
}

module.exports = { createUpdater }
