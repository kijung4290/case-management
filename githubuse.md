# 사무실·집 두 컴퓨터에서 GitHub로 작업하는 방법

이 문서는 `case-management` 프로젝트를 사무실 컴퓨터와 집 컴퓨터에서 번갈아 작업하기 위한 안내서입니다.

- GitHub 저장소: <https://github.com/kijung4290/case-management>
- 기본 브랜치: `main`
- 저장소 공개 범위: 공개(Public) — 로그인 없는 자동 설치·자동 업데이트 지원
- 자동 배포: `main` 브랜치에 코드를 푸시하면 GitHub Actions가 테스트·Windows 설치 파일(`CaseManagement-Setup-x.x.x.exe`)·차등 업데이트 파일(`latest.yml`, `.blockmap`)을 자동으로 빌드해 릴리스합니다. (실제 대상자 폴더와 `.env`는 `.gitignore`로 영구 제외됩니다.)

## 1. 가장 중요한 원칙

두 컴퓨터에서 같은 프로젝트를 안전하게 사용하려면 아래 순서를 지킵니다.

1. 작업을 시작하기 전에 `git pull --rebase origin main`
2. 파일을 수정한 뒤 테스트
3. `git add`와 `git commit`
4. 작업을 끝내기 전에 `git push origin main`

한 문장으로 기억하면 다음과 같습니다.

> 시작할 때 Pull, 끝낼 때 Push

사무실에서 Push하지 않은 작업은 집 컴퓨터에서 받을 수 없습니다. 반대로 집에서 Push하지 않은 작업도 사무실 컴퓨터에서 받을 수 없습니다.

## 2. GitHub로 동기화되는 파일과 동기화되지 않는 파일

### GitHub로 동기화되는 파일

- Python 소스 코드
- 문서와 사용설명서
- Markdown 서식 파일
- 테스트 코드
- `requirements.txt`
- 익명 예시인 `대상자/000(대상자이름)` 폴더

### 보안상 GitHub로 동기화되지 않는 파일

- `.env`에 저장된 API 키
- 실제 대상자의 개인정보 및 사례 기록
- `대상자/001...`과 같이 실제 사례가 저장된 폴더
- HWP, PDF, 이미지 등 대상자 원본자료
- `.venv`, `__pycache__`, `.pytest_cache` 같은 컴퓨터별 임시 파일

위 파일들은 `.gitignore`에서 제외합니다. 따라서 코드는 GitHub로 동기화되지만 실제 대상자 자료와 API 키는 컴퓨터마다 별도로 관리해야 합니다.

실제 사례자료는 기관에서 승인한 암호화 저장장치, 내부 서버, VPN 또는 보안 저장소만 이용해 전달합니다. 개인 이메일, 개인용 클라우드, 메신저 또는 GitHub에는 올리지 않습니다.

## 3. 각 컴퓨터에서 최초 한 번만 하는 설정

### 3.1 Git 설치 확인

PowerShell을 열고 다음 명령을 실행합니다.

```powershell
git --version
```

버전이 표시되면 설치된 것입니다. 명령을 찾을 수 없다는 메시지가 나오면 Git for Windows를 먼저 설치합니다.

### 3.2 Git 사용자 정보 설정

각 컴퓨터에서 한 번씩 설정합니다. 이름과 이메일은 본인의 GitHub 정보에 맞게 바꿉니다.

```powershell
git config --global user.name "GitHub 사용자 이름"
git config --global user.email "GitHub 이메일"
```

설정 확인:

```powershell
git config --global user.name
git config --global user.email
```

### 3.3 저장소 복제

처음 사용하는 컴퓨터에서는 `pull`이 아니라 `clone`을 합니다.

```powershell
cd "프로젝트를 저장할 상위 폴더"
git clone https://github.com/kijung4290/case-management.git
cd case-management
git status
```

비공개 저장소이므로 처음 연결할 때 GitHub 로그인 창이 나타날 수 있습니다. GitHub 계정 `kijung4290`으로 로그인하여 승인합니다. GitHub 비밀번호를 PowerShell에 직접 입력하거나 소스 코드에 저장하지 않습니다.

> 사무실 컴퓨터에 기존 `사례관리` 폴더가 있다면 먼저 `사례관리_기존백업`처럼 이름을 바꾸어 보관하고, 위 명령으로 새로 복제하는 방법이 가장 안전합니다. 새 저장소가 정상적으로 실행되는 것을 확인한 후 기존 폴더에서 `.env`와 실제 대상자 자료만 직접 옮깁니다.

### 3.4 Python 가상환경과 패키지 설치

GitHub는 `.venv`를 동기화하지 않으므로 컴퓨터마다 가상환경을 만들어야 합니다.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install -r requirements.txt
```

PowerShell 실행 정책 때문에 가상환경 활성화가 차단되면 현재 창에서만 다음 설정을 적용한 후 다시 활성화합니다.

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

### 3.5 `.env` 파일 만들기

`.env`는 GitHub에서 내려오지 않습니다. 사무실과 집 컴퓨터에 각각 직접 만듭니다.

```text
GEMINI_API_KEY=본인의_API_키
OPENAI_API_KEY=본인의_API_키
```

사용하지 않는 서비스의 키는 비워 두어도 됩니다. `.env` 파일을 다른 사람에게 전송하거나 GitHub에 올리지 않습니다.

### 3.6 설치 확인

```powershell
py -m pytest -q
streamlit run app.py
```

테스트가 통과하고 웹앱이 실행되면 준비가 완료된 것입니다.

## 4. 매일 작업을 시작할 때

작업할 컴퓨터에서 PowerShell을 열고 프로젝트 폴더로 이동합니다.

```powershell
cd "case-management 폴더 경로"
.\.venv\Scripts\Activate.ps1
git status
git pull --rebase origin main
```

`git status`에서 예상하지 못한 변경사항이 보이면 바로 Pull하지 말고 어떤 파일인지 먼저 확인합니다.

정상적인 시작 상태는 보통 다음과 같습니다.

```text
On branch main
Your branch is up to date with 'origin/main'.
nothing to commit, working tree clean
```

## 5. 작업 중 확인 방법

수정된 파일 확인:

```powershell
git status
```

실제 변경 내용 확인:

```powershell
git diff
```

테스트 실행:

```powershell
py -m pytest -q
```

한 번에 너무 많은 내용을 수정하기보다 기능 하나 또는 오류 하나 단위로 작업하면 두 컴퓨터 사이의 충돌을 줄일 수 있습니다.

## 6. 작업을 마치고 GitHub에 올릴 때

### 6.1 변경사항과 테스트 확인

```powershell
git status
git diff
py -m pytest -q
```

### 6.2 커밋할 파일 선택

프로젝트 안의 변경사항을 모두 올릴 때:

```powershell
git add .
```

특정 파일만 올릴 때:

```powershell
git add app.py
git add "templates/4. 과정기록지.md"
```

스테이징된 파일을 반드시 다시 확인합니다.

```powershell
git status
git diff --cached
```

`.env`나 실제 대상자 자료가 보이면 커밋하지 말고 다음 명령으로 스테이징에서 제외합니다.

```powershell
git restore --staged "제외할 파일 경로"
```

### 6.3 커밋 작성

```powershell
git commit -m "수정한 내용을 짧고 명확하게 설명"
```

예시:

```powershell
git commit -m "feat: 과정기록지 생성 기능 개선"
git commit -m "fix: 한글 파일 추출 오류 수정"
git commit -m "docs: GitHub 사용 안내 추가"
```

### 6.4 GitHub에 Push

```powershell
git push origin main
```

Push 후 다음 명령으로 상태를 확인합니다.

```powershell
git status
```

`Your branch is up to date with 'origin/main'`과 `working tree clean`이 표시되면 정상입니다.

## 7. 사무실과 집을 오가는 실제 예시

### 월요일 사무실

```powershell
git pull --rebase origin main
# 파일 수정
py -m pytest -q
git add .
git commit -m "feat: 욕구조사 출력 양식 개선"
git push origin main
```

### 월요일 저녁 집

```powershell
git pull --rebase origin main
# 사무실에서 수정한 내용이 내려왔는지 확인
git log -5 --oneline
```

집에서 추가로 작업했다면:

```powershell
# 파일 수정
py -m pytest -q
git add .
git commit -m "fix: 문서 저장 경로 처리 수정"
git push origin main
```

### 화요일 사무실

```powershell
git pull --rebase origin main
# 집에서 올린 변경사항을 받은 뒤 작업 시작
```

## 8. Push가 거절될 때

다른 컴퓨터에서 더 최신 내용이 GitHub에 올라가 있으면 다음과 같은 오류가 발생할 수 있습니다.

```text
rejected
non-fast-forward
```

현재 작업을 먼저 커밋한 다음 원격 변경사항을 받습니다.

```powershell
git status
git add .
git commit -m "현재 작업 임시 정리"
git pull --rebase origin main
py -m pytest -q
git push origin main
```

`git push --force` 또는 `git push -f`로 강제 덮어쓰지 않습니다. 다른 컴퓨터에서 올린 작업이 사라질 수 있습니다.

## 9. Pull할 때 충돌이 발생한 경우

두 컴퓨터에서 같은 파일의 같은 부분을 수정하면 충돌이 발생할 수 있습니다.

먼저 충돌 파일을 확인합니다.

```powershell
git status
```

충돌 파일에는 다음과 같은 표시가 생깁니다.

```text
<<<<<<< HEAD
내 컴퓨터의 내용
=======
GitHub에서 받은 내용
>>>>>>> 원격 커밋
```

필요한 내용을 하나로 정리하고 `<<<<<<<`, `=======`, `>>>>>>>` 표시를 모두 삭제합니다. 이후 다음 명령을 실행합니다.

```powershell
git add "충돌을 해결한 파일"
git rebase --continue
py -m pytest -q
git push origin main
```

충돌 해결이 어렵거나 처음 상태로 돌아가고 싶다면 다음 명령으로 진행 중인 rebase를 취소합니다.

```powershell
git rebase --abort
```

취소 후 파일을 임의로 삭제하거나 덮어쓰지 말고 백업한 다음 도움을 요청합니다.

## 10. 수정 중인데 다른 컴퓨터의 내용을 먼저 받아야 할 때

가장 안전한 방법은 현재 작업을 작은 커밋으로 저장한 후 Pull하는 것입니다.

```powershell
git add .
git commit -m "wip: 작업 중인 내용 저장"
git pull --rebase origin main
```

아직 커밋하고 싶지 않다면 임시 보관 기능을 사용할 수 있습니다.

```powershell
git stash push -u -m "Pull 전 임시 보관"
git pull --rebase origin main
git stash pop
```

`git stash pop` 이후 충돌이 발생할 수도 있으므로 반드시 `git status`와 테스트 결과를 확인합니다. 개인정보 파일까지 포함할 수 있는 `git stash --all`은 사용하지 않습니다.

## 11. 실수로 파일을 스테이징한 경우

아직 커밋하지 않았다면 다음 명령으로 스테이징만 취소할 수 있습니다. 파일 자체는 삭제되지 않습니다.

```powershell
git restore --staged "파일 경로"
```

개인정보나 API 키를 이미 커밋했지만 아직 Push하지 않았다면 더 진행하지 말고 도움을 요청합니다.

개인정보나 API 키를 이미 Push했다면 단순히 다음 커밋에서 삭제하는 것만으로는 부족합니다. Git 기록에 남을 수 있으므로 즉시 다음 조치를 합니다.

1. 해당 API 키 폐기 및 재발급
2. 저장소 접근 제한 확인
3. Git 기록에서 민감정보 제거
4. 개인정보 유출 대응 절차에 따라 보고

## 12. 충돌을 줄이는 운영 규칙

- 같은 시간에 두 컴퓨터에서 동시에 작업하지 않습니다.
- 컴퓨터를 바꾸기 전에 반드시 Push가 완료됐는지 확인합니다.
- 다른 컴퓨터에서는 반드시 Pull부터 합니다.
- 큰 작업 하나보다 작은 커밋 여러 개로 나눕니다.
- 커밋 메시지에 무엇을 수정했는지 구체적으로 적습니다.
- `main` 브랜치에는 테스트가 통과한 상태만 Push합니다.
- `git push --force`는 사용하지 않습니다.
- 실제 대상자 자료와 `.env`는 절대 커밋하지 않습니다.

## 13. 빠른 확인표

### 작업 시작 전

- [ ] 올바른 컴퓨터와 프로젝트 폴더인지 확인
- [ ] 가상환경 활성화
- [ ] `git status` 확인
- [ ] `git pull --rebase origin main` 실행

### 작업 종료 전

- [ ] `git diff`로 수정 내용 확인
- [ ] `py -m pytest -q` 통과
- [ ] `git add .` 실행
- [ ] `git status`에서 개인정보 파일이 없는지 확인
- [ ] `git commit` 실행
- [ ] `git push origin main` 실행
- [ ] 마지막 `git status`가 깨끗한지 확인

## 14. 가장 자주 사용하는 명령 모음

```powershell
# 작업 시작
git status
git pull --rebase origin main

# 변경사항 확인 및 테스트
git diff
py -m pytest -q

# 작업 저장 및 업로드
git add .
git status
git commit -m "변경 내용"
git push origin main

# 최근 작업 기록 확인
git log -5 --oneline

# 원격 저장소 확인
git remote -v
```

이 순서를 습관화하면 사무실과 집 컴퓨터에서 동일한 최신 코드를 안전하게 유지할 수 있습니다.

## 15. 실제 사례자료를 두 컴퓨터 사이에서 옮기는 방법

GitHub는 코드와 양식만 동기화합니다. `.env`, 실제 대상자 폴더, 상담기록과 원본자료는 GitHub로 이동하지 않습니다.

실제 사례자료를 옮겨야 하고 기관의 보안 기준상 허용되는 경우에는 앱의 `백업·설정` 메뉴를 사용합니다.

### 사용하던 컴퓨터에서

1. 앱에서 `백업·설정`으로 이동합니다.
2. `암호화 내보내기`에서 대상자를 확인합니다.
3. 12자 이상의 긴 백업 암호를 두 번 입력합니다.
4. `암호화 백업 만들기`를 누릅니다.
5. 생성된 `.cmbak` 파일을 기관에서 승인한 저장매체에 보관합니다.
6. 암호는 백업 파일과 다른 방법으로 전달합니다.

### 다른 컴퓨터에서

1. 먼저 GitHub 코드를 Pull하여 앱을 최신 상태로 만듭니다.
2. 앱에서 `백업·설정` → `암호화 가져오기`를 엽니다.
3. `.cmbak` 파일과 백업 암호를 입력합니다.
4. 같은 대상자 폴더가 있다면 자동 덮어쓰기하지 말고 내용을 먼저 확인합니다.
5. 가져온 뒤 대상자 맥락, 상담기록, 원본자료와 다음 행동을 확인합니다.

`.cmbak` 파일은 암호화되어 있지만 여전히 개인정보 자료입니다. 개인 이메일, 개인용 클라우드, 메신저에 올리지 말고 기관의 개인정보 처리 지침을 따릅니다. `.env`와 API 키는 백업에 포함되지 않으므로 각 컴퓨터에서 별도로 설정합니다.
