"""Windows 64비트용 독립 Python 런타임과 의존 패키지를 tmp/python-runtime에 구성한다."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = PROJECT_ROOT / "tmp" / "cache"
RUNTIME_DIR = PROJECT_ROOT / "tmp" / "python-runtime"
REQUIREMENTS_FILE = PROJECT_ROOT / "requirements.txt"

PYTHON_VERSION = "3.13.3"
PYTHON_ABI = "3.13"
EMBED_FILENAME = f"python-{PYTHON_VERSION}-embed-amd64.zip"
EMBED_URL = f"https://www.python.org/ftp/python/{PYTHON_VERSION}/{EMBED_FILENAME}"
EMBED_PTH = "python313._pth"

DEV_ONLY_PACKAGES = {"pytest"}

SMOKE_IMPORTS = [
    "streamlit",
    "fitz",
    "cryptography",
    "openai",
    "google.genai",
    "docx",
    "openpyxl",
    "xlrd",
    "pptx",
    "olefile",
    "pypdf",
    "chardet",
    "dotenv",
]


def download_embeddable_python() -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    target = CACHE_DIR / EMBED_FILENAME
    if target.is_file() and target.stat().st_size > 1_000_000:
        print(f"캐시된 Embeddable Python 사용: {target}")
        return target
    print(f"Embeddable Python 내려받는 중: {EMBED_URL}")
    temp = target.with_suffix(".zip.part")
    with urllib.request.urlopen(EMBED_URL, timeout=120) as response, temp.open("wb") as out:
        shutil.copyfileobj(response, out)
    temp.replace(target)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    print(f"다운로드 완료 ({target.stat().st_size:,} bytes, SHA-256: {digest[:16]}...)")
    return target


def write_runtime_requirements() -> Path:
    lines: list[str] = []
    for raw in REQUIREMENTS_FILE.read_text(encoding="utf-8").splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        pkg = stripped.split("==")[0].split(">=")[0].split("<=")[0].split("<")[0].split(">")[0].split("[")[0].strip().lower()
        if pkg in DEV_ONLY_PACKAGES:
            continue
        lines.append(stripped)
    out = PROJECT_ROOT / "tmp" / "requirements-runtime.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return out


def prepare_runtime(archive: Path, req_file: Path) -> None:
    if RUNTIME_DIR.exists():
        shutil.rmtree(RUNTIME_DIR)
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(archive) as zf:
        zf.extractall(RUNTIME_DIR)

    site_packages = RUNTIME_DIR / "Lib" / "site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)

    # _pth 파일에서 site 모듈과 site-packages, 상위 앱 폴더(../app)를 활성화한다.
    pth_file = RUNTIME_DIR / EMBED_PTH
    pth_file.write_text(
        "python313.zip\n.\nLib/site-packages\n../app\nimport site\n",
        encoding="utf-8",
        newline="\n",
    )

    cmd = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--python-version",
        PYTHON_ABI,
        "--platform",
        "win_amd64",
        "--implementation",
        "cp",
        "--only-binary=:all:",
        "--upgrade",
        "--no-compile",
        "--no-warn-script-location",
        "--target",
        str(site_packages),
        "-r",
        str(req_file),
    ]
    print("런타임 의존 패키지 설치 중...")
    subprocess.run(cmd, check=True)

    # 패키지 크기 절감을 위해 __pycache__만 안전하게 제거한다.
    for cache_dir in list(site_packages.rglob("__pycache__")):
        if cache_dir.is_dir():
            shutil.rmtree(cache_dir, ignore_errors=True)


def verify_runtime() -> None:
    python_exe = RUNTIME_DIR / "python.exe"
    if not python_exe.is_file():
        raise RuntimeError(f"런타임 python.exe가 없습니다: {python_exe}")

    check_code = (
        "import importlib, streamlit; "
        f"mods = {SMOKE_IMPORTS!r}; "
        "[importlib.import_module(m) for m in mods]; "
        "print('Runtime OK · Streamlit', streamlit.__version__)"
    )
    env = dict(os.environ)
    env["PYTHONNOUSERSITE"] = "1"
    env.pop("PYTHONPATH", None)
    subprocess.run([str(python_exe), "-I", "-c", check_code], check=True, env=env)


def main() -> None:
    archive = download_embeddable_python()
    req_file = write_runtime_requirements()
    prepare_runtime(archive, req_file)
    verify_runtime()
    print(f"독립 Python 런타임 준비 완료: {RUNTIME_DIR}")


if __name__ == "__main__":
    main()
