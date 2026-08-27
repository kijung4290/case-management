"""Encrypted, integrity-checked backup and restore for one subject folder.

The public API intentionally operates on exactly one subject directory.  Backups
are opaque ``.cmbak`` files: a small, non-sensitive format header followed by an
AES-256-GCM authenticated ciphertext containing a ZIP archive and manifest.

This module never calls ``ZipFile.extract``/``extractall``.  Every member is
validated and copied into a temporary directory before that directory is moved
into place.  This keeps restore failures from leaving a half-imported subject.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import stat
import struct
import tempfile
import unicodedata
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt


RECOMMENDED_EXTENSION = ".cmbak"
FORMAT_NAME = "case-management-backup"
FORMAT_VERSION = 1
MANIFEST_NAME = "manifest.json"
MANIFEST_FORMAT = "case-management-subject"

_MAGIC = b"CMBACKUP"
_HEADER_LENGTH = struct.Struct(">I")
_SALT_BYTES = 16
_NONCE_BYTES = 12
_KEY_BYTES = 32
_SCRYPT_N = 2**15
_SCRYPT_R = 8
_SCRYPT_P = 1
_MIN_EXPORT_PASSWORD_LENGTH = 10

# Restore limits are deliberately checked both against ZIP metadata and against
# bytes actually read.  This bounds work even for deliberately malformed ZIPs.
MAX_FILES = 5_000
MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED_BYTES = 512 * 1024 * 1024
MAX_BACKUP_BYTES = 576 * 1024 * 1024
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_HEADER_BYTES = 16 * 1024
MAX_COMPRESSION_RATIO = 250
_RATIO_CHECK_MIN_BYTES = 64 * 1024

_EXCLUDED_DIRECTORY_NAMES = {
    ".cache",
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".venv",
    "__pycache__",
    "cache",
    "caches",
    "node_modules",
    "temp",
    "tmp",
    "venv",
}
_EXCLUDED_FILE_SUFFIXES = {
    ".bak",
    ".orig",
    ".pyc",
    ".pyo",
    ".swp",
    ".swo",
    ".temp",
    ".tmp",
}
_WINDOWS_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{number}" for number in range(1, 10)),
    *(f"lpt{number}" for number in range(1, 10)),
}
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class BackupError(RuntimeError):
    """Base class for errors safe to show in the application UI."""


class BackupFormatError(BackupError):
    """The file is not a supported case-management backup."""


class BackupAuthenticationError(BackupError):
    """Authentication failed; the password or ciphertext is not valid."""


class BackupSecurityError(BackupError):
    """Unsafe content or an exceeded safety limit was detected."""


class BackupConflictError(BackupError):
    """An operation would overwrite an existing file or subject."""


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _password_bytes(password: str, *, for_export: bool) -> bytes:
    if not isinstance(password, str):
        raise TypeError("백업 암호는 문자열이어야 합니다.")
    if not password:
        raise ValueError("백업 암호를 입력해 주세요.")
    if for_export and len(password) < _MIN_EXPORT_PASSWORD_LENGTH:
        raise ValueError(
            f"백업 암호는 {_MIN_EXPORT_PASSWORD_LENGTH}자 이상으로 설정해 주세요."
        )
    return password.encode("utf-8")


def _derive_key(password: bytes, salt: bytes, *, n: int, r: int, p: int) -> bytes:
    return Scrypt(salt=salt, length=_KEY_BYTES, n=n, r=r, p=p).derive(password)


def _b64encode(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def _b64decode(value: Any, *, expected_length: int) -> bytes:
    if not isinstance(value, str):
        raise BackupFormatError("백업 보안 헤더가 올바르지 않습니다.")
    try:
        decoded = base64.b64decode(value, validate=True)
    except (ValueError, TypeError) as exc:
        raise BackupFormatError("백업 보안 헤더가 올바르지 않습니다.") from exc
    if len(decoded) != expected_length:
        raise BackupFormatError("백업 보안 헤더가 올바르지 않습니다.")
    return decoded


def _encrypt_payload(payload: bytes, password: str) -> bytes:
    """Pack encrypted bytes in format v1 (private helper, useful for tests)."""
    password_bytes = _password_bytes(password, for_export=True)
    salt = secrets.token_bytes(_SALT_BYTES)
    nonce = secrets.token_bytes(_NONCE_BYTES)
    header = {
        "cipher": {"name": "AES-256-GCM", "nonce": _b64encode(nonce)},
        "format": FORMAT_NAME,
        "kdf": {
            "length": _KEY_BYTES,
            "n": _SCRYPT_N,
            "name": "scrypt",
            "p": _SCRYPT_P,
            "r": _SCRYPT_R,
            "salt": _b64encode(salt),
        },
        "version": FORMAT_VERSION,
    }
    header_bytes = _json_bytes(header)
    prefix = _MAGIC + bytes((FORMAT_VERSION,)) + _HEADER_LENGTH.pack(len(header_bytes))
    authenticated_header = prefix + header_bytes
    key = _derive_key(
        password_bytes,
        salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
    )
    ciphertext = AESGCM(key).encrypt(nonce, payload, authenticated_header)
    return authenticated_header + ciphertext


def _validate_kdf_parameters(kdf: Any) -> tuple[int, int, int, bytes]:
    if not isinstance(kdf, dict) or kdf.get("name") != "scrypt":
        raise BackupFormatError("지원하지 않는 백업 키 생성 방식입니다.")
    try:
        n = int(kdf["n"])
        r = int(kdf["r"])
        p = int(kdf["p"])
        length = int(kdf["length"])
    except (KeyError, TypeError, ValueError) as exc:
        raise BackupFormatError("백업 키 생성 설정이 올바르지 않습니다.") from exc
    # Bounds prevent a crafted unauthenticated header from causing resource DoS.
    if (
        n < 2**14
        or n > 2**18
        or n & (n - 1)
        or not 1 <= r <= 16
        or not 1 <= p <= 4
        or length != _KEY_BYTES
        or 128 * n * r > 256 * 1024 * 1024
    ):
        raise BackupFormatError("백업 키 생성 설정이 안전 범위를 벗어났습니다.")
    salt = _b64decode(kdf.get("salt"), expected_length=_SALT_BYTES)
    return n, r, p, salt


def _decrypt_payload(data: bytes, password: str) -> bytes:
    password_bytes = _password_bytes(password, for_export=False)
    minimum = len(_MAGIC) + 1 + _HEADER_LENGTH.size + 16
    if len(data) < minimum or not data.startswith(_MAGIC):
        raise BackupFormatError("지원하는 사례관리 백업 파일이 아닙니다.")
    version_offset = len(_MAGIC)
    version = data[version_offset]
    if version != FORMAT_VERSION:
        raise BackupFormatError(f"지원하지 않는 백업 버전입니다: {version}")
    length_offset = version_offset + 1
    header_length = _HEADER_LENGTH.unpack_from(data, length_offset)[0]
    if header_length <= 0 or header_length > MAX_HEADER_BYTES:
        raise BackupFormatError("백업 보안 헤더의 크기가 올바르지 않습니다.")
    header_start = length_offset + _HEADER_LENGTH.size
    header_end = header_start + header_length
    if header_end + 16 > len(data):
        raise BackupFormatError("백업 파일이 완전하지 않습니다.")
    header_bytes = data[header_start:header_end]
    try:
        header = json.loads(header_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupFormatError("백업 보안 헤더를 읽을 수 없습니다.") from exc
    if (
        not isinstance(header, dict)
        or header.get("format") != FORMAT_NAME
        or header.get("version") != FORMAT_VERSION
    ):
        raise BackupFormatError("백업 보안 헤더가 올바르지 않습니다.")
    n, r, p, salt = _validate_kdf_parameters(header.get("kdf"))
    cipher = header.get("cipher")
    if not isinstance(cipher, dict) or cipher.get("name") != "AES-256-GCM":
        raise BackupFormatError("지원하지 않는 백업 암호화 방식입니다.")
    nonce = _b64decode(cipher.get("nonce"), expected_length=_NONCE_BYTES)
    key = _derive_key(password_bytes, salt, n=n, r=r, p=p)
    try:
        return AESGCM(key).decrypt(nonce, data[header_end:], data[:header_end])
    except InvalidTag:
        # Intentionally do not reveal whether the password or the file was wrong.
        raise BackupAuthenticationError(
            "암호가 올바르지 않거나 백업 파일이 변조되었습니다."
        ) from None


def _is_excluded(relative: Path, *, is_directory: bool) -> bool:
    parts = tuple(part.casefold() for part in relative.parts)
    if any(part in _EXCLUDED_DIRECTORY_NAMES for part in parts[:-1]):
        return True
    name = relative.name.casefold()
    if is_directory:
        return name in _EXCLUDED_DIRECTORY_NAMES
    if name == ".env" or name.startswith(".env."):
        return True
    if name.startswith("~$") or name.endswith("~"):
        return True
    if Path(name).suffix.casefold() in _EXCLUDED_FILE_SUFFIXES:
        return True
    return False


def _is_link_like(path: Path) -> bool:
    """Treat Windows junctions/reparse directories like symbolic links."""
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    return bool(is_junction and is_junction())


def _collect_source_files(subject_dir: Path) -> tuple[list[tuple[Path, str]], int]:
    files: list[tuple[Path, str]] = []
    excluded_count = 0
    total_size = 0
    for current, directory_names, file_names in os.walk(
        subject_dir, topdown=True, followlinks=False
    ):
        current_path = Path(current)
        kept_directories: list[str] = []
        for name in directory_names:
            path = current_path / name
            relative = path.relative_to(subject_dir)
            if _is_excluded(relative, is_directory=True):
                excluded_count += 1
                continue
            if _is_link_like(path):
                raise BackupSecurityError(
                    f"심볼릭 링크는 백업할 수 없습니다: {relative.as_posix()}"
                )
            kept_directories.append(name)
        directory_names[:] = kept_directories

        for name in file_names:
            path = current_path / name
            relative_path = path.relative_to(subject_dir)
            if _is_excluded(relative_path, is_directory=False):
                excluded_count += 1
                continue
            if _is_link_like(path):
                raise BackupSecurityError(
                    f"심볼릭 링크는 백업할 수 없습니다: {relative_path.as_posix()}"
                )
            try:
                file_stat = path.stat(follow_symlinks=False)
            except OSError as exc:
                raise BackupError(
                    f"백업할 파일을 확인할 수 없습니다: {relative_path.as_posix()}"
                ) from exc
            if not stat.S_ISREG(file_stat.st_mode):
                raise BackupSecurityError(
                    f"일반 파일이 아닌 항목은 백업할 수 없습니다: {relative_path.as_posix()}"
                )
            if file_stat.st_size > MAX_FILE_BYTES:
                raise BackupSecurityError(
                    f"파일 크기가 백업 허용 범위를 넘습니다: {relative_path.as_posix()}"
                )
            total_size += file_stat.st_size
            if total_size > MAX_TOTAL_UNCOMPRESSED_BYTES:
                raise BackupSecurityError("대상자 폴더의 전체 백업 크기가 허용 범위를 넘습니다.")
            relative = relative_path.as_posix()
            _validate_relative_path(relative)
            files.append((path, relative))
            if len(files) > MAX_FILES:
                raise BackupSecurityError("백업할 파일 수가 허용 범위를 넘습니다.")
    files.sort(key=lambda item: unicodedata.normalize("NFC", item[1]).casefold())
    _ensure_unique_paths(relative for _, relative in files)
    return files, excluded_count


def _zip_info(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (stat.S_IFREG | 0o600) << 16
    return info


def _build_zip(subject_dir: Path) -> tuple[bytes, dict[str, Any], int]:
    source_files, excluded_count = _collect_source_files(subject_dir)
    manifest_files: list[dict[str, Any]] = []
    total_bytes = 0
    buffer = io.BytesIO()
    try:
        with zipfile.ZipFile(
            buffer, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
        ) as archive:
            for source, relative in source_files:
                digest = hashlib.sha256()
                actual_size = 0
                with source.open("rb") as input_stream, archive.open(
                    _zip_info(f"files/{relative}"), "w"
                ) as output_stream:
                    while chunk := input_stream.read(1024 * 1024):
                        actual_size += len(chunk)
                        total_bytes += len(chunk)
                        if actual_size > MAX_FILE_BYTES:
                            raise BackupSecurityError(
                                f"백업 중 파일 크기가 허용 범위를 넘었습니다: {relative}"
                            )
                        if total_bytes > MAX_TOTAL_UNCOMPRESSED_BYTES:
                            raise BackupSecurityError(
                                "백업 중 전체 파일 크기가 허용 범위를 넘었습니다."
                            )
                        digest.update(chunk)
                        output_stream.write(chunk)
                manifest_files.append(
                    {"path": relative, "sha256": digest.hexdigest(), "size": actual_size}
                )
            manifest = {
                "created_at": _now(),
                "files": manifest_files,
                "format": MANIFEST_FORMAT,
                "subject_name": subject_dir.name,
                "version": FORMAT_VERSION,
            }
            manifest_bytes = _json_bytes(manifest)
            if len(manifest_bytes) > MAX_MANIFEST_BYTES:
                raise BackupSecurityError("백업 파일 목록이 허용 범위를 넘습니다.")
            archive.writestr(_zip_info(MANIFEST_NAME), manifest_bytes)
    except OSError as exc:
        raise BackupError("대상자 폴더의 파일을 읽는 중 오류가 발생했습니다.") from exc
    return buffer.getvalue(), manifest, excluded_count


def _validate_subject_name(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > 128:
        raise BackupSecurityError("백업의 대상자 폴더 이름이 올바르지 않습니다.")
    if value in {".", ".."} or value[-1] in {" ", "."}:
        raise BackupSecurityError("백업의 대상자 폴더 이름이 안전하지 않습니다.")
    if _WINDOWS_INVALID.search(value):
        raise BackupSecurityError("백업의 대상자 폴더 이름이 안전하지 않습니다.")
    stem = value.split(".", 1)[0].casefold()
    if stem in _WINDOWS_RESERVED:
        raise BackupSecurityError("백업의 대상자 폴더 이름이 안전하지 않습니다.")
    return value


def _validate_relative_path(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise BackupSecurityError("백업에 올바르지 않은 파일 경로가 있습니다.")
    if "\\" in value or "\x00" in value or value.startswith("/"):
        raise BackupSecurityError("백업에서 안전하지 않은 파일 경로를 발견했습니다.")
    raw_parts = value.split("/")
    if any(not part or part in {".", ".."} for part in raw_parts):
        raise BackupSecurityError("백업에서 안전하지 않은 파일 경로를 발견했습니다.")
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value:
        raise BackupSecurityError("백업에서 안전하지 않은 파일 경로를 발견했습니다.")
    for part in raw_parts:
        if _WINDOWS_INVALID.search(part) or part[-1] in {" ", "."}:
            raise BackupSecurityError("백업에서 안전하지 않은 파일 경로를 발견했습니다.")
        if part.split(".", 1)[0].casefold() in _WINDOWS_RESERVED:
            raise BackupSecurityError("백업에서 안전하지 않은 파일 경로를 발견했습니다.")
    return value


def _normalized_path_key(value: str) -> str:
    return unicodedata.normalize("NFC", value).casefold()


def _ensure_unique_paths(paths: Any) -> None:
    seen: set[str] = set()
    for path in paths:
        key = _normalized_path_key(path)
        if key in seen:
            raise BackupSecurityError("백업에 서로 충돌하는 파일 경로가 있습니다.")
        seen.add(key)


def _read_backup_input(backup: str | Path | bytes | bytearray) -> tuple[bytes, str | None]:
    if isinstance(backup, (bytes, bytearray)):
        data = bytes(backup)
        source_path = None
    elif isinstance(backup, (str, Path)):
        path = Path(backup).expanduser()
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise BackupError("백업 파일을 읽을 수 없습니다.") from exc
        if size > MAX_BACKUP_BYTES:
            raise BackupSecurityError("백업 파일 크기가 허용 범위를 넘습니다.")
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise BackupError("백업 파일을 읽을 수 없습니다.") from exc
        source_path = str(path.resolve())
    else:
        raise TypeError("backup은 파일 경로 또는 bytes여야 합니다.")
    if len(data) > MAX_BACKUP_BYTES:
        raise BackupSecurityError("백업 파일 크기가 허용 범위를 넘습니다.")
    return data, source_path


def _validate_zip_entry(info: zipfile.ZipInfo) -> None:
    name = _validate_relative_path(info.filename)
    if info.is_dir() or name.endswith("/"):
        raise BackupSecurityError("백업에 예상하지 못한 디렉터리 항목이 있습니다.")
    unix_mode = info.external_attr >> 16
    file_type = stat.S_IFMT(unix_mode)
    if file_type == stat.S_IFLNK:
        raise BackupSecurityError("백업에서 심볼릭 링크를 발견했습니다.")
    if file_type not in (0, stat.S_IFREG):
        raise BackupSecurityError("백업에서 일반 파일이 아닌 항목을 발견했습니다.")
    if info.flag_bits & 0x1:
        raise BackupSecurityError("백업 내부에 지원하지 않는 이중 암호화 파일이 있습니다.")
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise BackupSecurityError("백업 내부에 지원하지 않는 압축 방식이 있습니다.")
    if info.file_size < 0 or info.file_size > MAX_FILE_BYTES:
        raise BackupSecurityError("백업 내부 파일 크기가 허용 범위를 넘습니다.")
    if (
        info.filename != MANIFEST_NAME
        and info.file_size >= _RATIO_CHECK_MIN_BYTES
        and info.file_size / max(info.compress_size, 1) > MAX_COMPRESSION_RATIO
    ):
        raise BackupSecurityError("과도하게 압축된 파일이 있어 가져오기를 중단했습니다.")


def _read_zip_member(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    limit: int,
) -> bytes:
    result = bytearray()
    try:
        with archive.open(info, "r") as stream:
            while chunk := stream.read(min(1024 * 1024, limit + 1 - len(result))):
                result.extend(chunk)
                if len(result) > limit:
                    raise BackupSecurityError("백업 내부 파일 크기가 허용 범위를 넘습니다.")
    except (RuntimeError, zipfile.BadZipFile, OSError) as exc:
        raise BackupFormatError("백업 내부 파일을 정상적으로 읽을 수 없습니다.") from exc
    return bytes(result)


def _load_and_validate_manifest(
    archive: zipfile.ZipFile,
) -> tuple[dict[str, Any], dict[str, zipfile.ZipInfo]]:
    infos = archive.infolist()
    if not infos or len(infos) > MAX_FILES + 1:
        raise BackupSecurityError("백업 내부 파일 수가 허용 범위를 벗어났습니다.")
    _ensure_unique_paths(info.filename for info in infos)
    info_by_name: dict[str, zipfile.ZipInfo] = {}
    declared_total = 0
    for info in infos:
        _validate_zip_entry(info)
        info_by_name[info.filename] = info
        if info.filename != MANIFEST_NAME:
            declared_total += info.file_size
            if declared_total > MAX_TOTAL_UNCOMPRESSED_BYTES:
                raise BackupSecurityError("백업의 압축 해제 크기가 허용 범위를 넘습니다.")
    manifest_info = info_by_name.get(MANIFEST_NAME)
    if manifest_info is None or manifest_info.file_size > MAX_MANIFEST_BYTES:
        raise BackupFormatError("백업 파일 목록을 찾을 수 없거나 크기가 올바르지 않습니다.")
    manifest_bytes = _read_zip_member(archive, manifest_info, limit=MAX_MANIFEST_BYTES)
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupFormatError("백업 파일 목록을 읽을 수 없습니다.") from exc
    if (
        not isinstance(manifest, dict)
        or manifest.get("format") != MANIFEST_FORMAT
        or manifest.get("version") != FORMAT_VERSION
        or not isinstance(manifest.get("created_at"), str)
        or not isinstance(manifest.get("files"), list)
    ):
        raise BackupFormatError("백업 파일 목록의 형식이 올바르지 않습니다.")
    _validate_subject_name(manifest.get("subject_name"))
    manifest_files = manifest["files"]
    if len(manifest_files) > MAX_FILES:
        raise BackupSecurityError("백업 내부 파일 수가 허용 범위를 넘습니다.")
    validated_paths: list[str] = []
    expected_names = {MANIFEST_NAME}
    manifest_total = 0
    for entry in manifest_files:
        if not isinstance(entry, dict) or set(entry) != {"path", "sha256", "size"}:
            raise BackupFormatError("백업 파일 목록의 항목이 올바르지 않습니다.")
        relative = _validate_relative_path(entry.get("path"))
        size = entry.get("size")
        digest = entry.get("sha256")
        if isinstance(size, bool) or not isinstance(size, int) or not 0 <= size <= MAX_FILE_BYTES:
            raise BackupFormatError("백업 파일 목록의 크기 정보가 올바르지 않습니다.")
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise BackupFormatError("백업 파일 목록의 해시 정보가 올바르지 않습니다.")
        member_name = f"files/{relative}"
        member = info_by_name.get(member_name)
        if member is None or member.file_size != size:
            raise BackupFormatError("백업 파일 목록과 실제 파일이 일치하지 않습니다.")
        validated_paths.append(relative)
        expected_names.add(member_name)
        manifest_total += size
        if manifest_total > MAX_TOTAL_UNCOMPRESSED_BYTES:
            raise BackupSecurityError("백업의 압축 해제 크기가 허용 범위를 넘습니다.")
    _ensure_unique_paths(validated_paths)
    if set(info_by_name) != expected_names:
        raise BackupSecurityError("백업 파일 목록에 없는 항목이 포함되어 있습니다.")
    return manifest, info_by_name


def _extract_verified(
    archive: zipfile.ZipFile,
    manifest: dict[str, Any],
    info_by_name: dict[str, zipfile.ZipInfo],
    temporary_directory: Path,
) -> int:
    total_actual = 0
    for entry in manifest["files"]:
        relative = entry["path"]
        parts = PurePosixPath(relative).parts
        destination = temporary_directory.joinpath(*parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        actual_size = 0
        member = info_by_name[f"files/{relative}"]
        try:
            with archive.open(member, "r") as input_stream, destination.open("xb") as output:
                while chunk := input_stream.read(1024 * 1024):
                    actual_size += len(chunk)
                    total_actual += len(chunk)
                    if actual_size > entry["size"] or actual_size > MAX_FILE_BYTES:
                        raise BackupSecurityError(
                            "백업 내부 파일의 실제 크기가 목록과 다릅니다."
                        )
                    if total_actual > MAX_TOTAL_UNCOMPRESSED_BYTES:
                        raise BackupSecurityError(
                            "백업의 실제 압축 해제 크기가 허용 범위를 넘습니다."
                        )
                    digest.update(chunk)
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
        except BackupError:
            raise
        except (RuntimeError, zipfile.BadZipFile, OSError) as exc:
            raise BackupFormatError("백업 내부 파일을 정상적으로 복원할 수 없습니다.") from exc
        if actual_size != entry["size"] or digest.hexdigest() != entry["sha256"]:
            raise BackupSecurityError("백업 파일의 무결성 검증에 실패했습니다.")
        try:
            destination.chmod(stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
    return total_actual


def _choose_target(root: Path, subject_name: str, on_conflict: str) -> tuple[Path, bool]:
    target = root / subject_name
    if not target.exists():
        return target, False
    if on_conflict == "error":
        raise BackupConflictError(
            "같은 이름의 대상자 폴더가 이미 있습니다. 기존 자료는 덮어쓰지 않았습니다."
        )
    for number in range(2, 10_000):
        candidate = root / f"{subject_name}_가져옴_{number}"
        if not candidate.exists():
            return candidate, True
    raise BackupConflictError("충돌하지 않는 새 대상자 폴더 이름을 만들 수 없습니다.")


def _files_metadata(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"path": item["path"], "size": item["size"], "sha256": item["sha256"]}
        for item in manifest["files"]
    ]


def export_subject_bytes(subject_dir: str | Path, password: str) -> tuple[bytes, dict[str, Any]]:
    """Return an encrypted backup and JSON-serialisable audit metadata.

    The source directory itself must not be a symlink.  ``.env`` variants,
    caches, virtual environments, bytecode, editor swap files and temporary
    files/directories are excluded before the manifest is built.
    """
    source_path = Path(subject_dir).expanduser()
    if _is_link_like(source_path):
        raise BackupSecurityError("심볼릭 링크 대상 폴더는 백업할 수 없습니다.")
    try:
        source = source_path.resolve(strict=True)
    except OSError as exc:
        raise BackupError("백업할 대상자 폴더를 찾을 수 없습니다.") from exc
    if not source.is_dir():
        raise BackupError("백업할 경로가 대상자 폴더가 아닙니다.")
    _validate_subject_name(source.name)
    payload, manifest, excluded_count = _build_zip(source)
    encrypted = _encrypt_payload(payload, password)
    if len(encrypted) > MAX_BACKUP_BYTES:
        raise BackupSecurityError("생성된 백업 파일 크기가 허용 범위를 넘습니다.")
    metadata = {
        "archive_sha256": hashlib.sha256(encrypted).hexdigest(),
        "event": "subject_backup_exported",
        "excluded_item_count": excluded_count,
        "file_count": len(manifest["files"]),
        "files": _files_metadata(manifest),
        "format_version": FORMAT_VERSION,
        "recommended_extension": RECOMMENDED_EXTENSION,
        "subject_name": manifest["subject_name"],
        "timestamp": _now(),
        "total_bytes": sum(item["size"] for item in manifest["files"]),
    }
    return encrypted, metadata


def _write_atomic(destination: Path, data: bytes, *, overwrite: bool) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and not overwrite:
        raise BackupConflictError("같은 이름의 백업 파일이 이미 있습니다.")
    handle, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
    )
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.chmod(temporary_name, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        if destination.exists() and not overwrite:
            raise BackupConflictError("같은 이름의 백업 파일이 이미 있습니다.")
        os.replace(temporary_name, destination)
    except Exception:
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise


def export_subject(
    subject_dir: str | Path,
    destination: str | Path,
    password: str,
    *,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Encrypt one subject folder to ``destination`` and return audit metadata."""
    source_path = Path(subject_dir).expanduser()
    destination_path = Path(destination).expanduser()
    try:
        source_resolved = source_path.resolve(strict=True)
        destination_resolved = destination_path.resolve(strict=False)
        destination_resolved.relative_to(source_resolved)
    except ValueError:
        pass
    except OSError as exc:
        raise BackupError("백업 경로를 확인할 수 없습니다.") from exc
    else:
        raise BackupSecurityError("백업 파일은 대상자 폴더 밖에 저장해 주세요.")
    if destination_path.exists() and destination_path.is_dir():
        raise BackupConflictError("백업 저장 경로에 같은 이름의 폴더가 있습니다.")
    if destination_path.exists() and not overwrite:
        raise BackupConflictError("같은 이름의 백업 파일이 이미 있습니다.")
    encrypted, metadata = export_subject_bytes(source_path, password)
    _write_atomic(destination_path, encrypted, overwrite=overwrite)
    result = dict(metadata)
    result["archive_path"] = str(destination_path.resolve())
    return result


def import_subject(
    backup: str | Path | bytes | bytearray,
    destination_root: str | Path,
    password: str,
    *,
    on_conflict: str = "error",
) -> dict[str, Any]:
    """Safely import one encrypted subject backup.

    ``on_conflict='error'`` (the default) never writes when a subject with the
    same name exists.  ``on_conflict='rename'`` imports under a ``_가져옴_N``
    suffix.  Existing subject directories are never overwritten.
    """
    if on_conflict not in {"error", "rename"}:
        raise ValueError("on_conflict는 'error' 또는 'rename'이어야 합니다.")
    data, source_archive_path = _read_backup_input(backup)
    payload = _decrypt_payload(data, password)
    root_input = Path(destination_root).expanduser()
    if _is_link_like(root_input):
        raise BackupSecurityError("가져오기 대상 폴더로 심볼릭 링크를 사용할 수 없습니다.")
    try:
        root_input.mkdir(parents=True, exist_ok=True)
        root = root_input.resolve(strict=True)
    except OSError as exc:
        raise BackupError("가져오기 대상 폴더를 준비할 수 없습니다.") from exc
    if not root.is_dir():
        raise BackupError("가져오기 대상 경로가 폴더가 아닙니다.")

    temporary_path: Path | None = None
    try:
        try:
            archive = zipfile.ZipFile(io.BytesIO(payload), mode="r")
        except zipfile.BadZipFile as exc:
            raise BackupFormatError("암호화된 백업의 내부 형식이 올바르지 않습니다.") from exc
        with archive:
            manifest, info_by_name = _load_and_validate_manifest(archive)
            subject_name = _validate_subject_name(manifest["subject_name"])
            # Detect conflicts before doing potentially expensive extraction.
            target, renamed = _choose_target(root, subject_name, on_conflict)
            temporary_path = Path(tempfile.mkdtemp(prefix=".cm-import-", dir=root))
            total_bytes = _extract_verified(
                archive, manifest, info_by_name, temporary_path
            )
        # Re-check immediately before the atomic same-filesystem rename.  On
        # Windows os.rename also fails rather than replacing an existing folder.
        if target.exists():
            if on_conflict == "error":
                raise BackupConflictError(
                    "같은 이름의 대상자 폴더가 이미 있습니다. 기존 자료는 덮어쓰지 않았습니다."
                )
            target, renamed = _choose_target(root, subject_name, on_conflict)
        os.rename(temporary_path, target)
        temporary_path = None
    except BackupError:
        raise
    except FileExistsError as exc:
        raise BackupConflictError(
            "가져오는 동안 같은 이름의 대상자 폴더가 생겼습니다. 기존 자료는 덮어쓰지 않았습니다."
        ) from exc
    except OSError as exc:
        raise BackupError("검증된 대상자 자료를 최종 위치로 옮길 수 없습니다.") from exc
    finally:
        if temporary_path is not None:
            try:
                if temporary_path.parent.resolve() == root:
                    shutil.rmtree(temporary_path)
            except OSError:
                pass

    result = {
        "destination_path": str(target.resolve()),
        "event": "subject_backup_imported",
        "file_count": len(manifest["files"]),
        "files": _files_metadata(manifest),
        "format_version": FORMAT_VERSION,
        "renamed": renamed,
        "source_archive_sha256": hashlib.sha256(data).hexdigest(),
        "subject_name": target.name,
        "timestamp": _now(),
        "total_bytes": total_bytes,
    }
    if source_archive_path is not None:
        result["source_archive_path"] = source_archive_path
    return result


__all__ = [
    "BackupAuthenticationError",
    "BackupConflictError",
    "BackupError",
    "BackupFormatError",
    "BackupSecurityError",
    "FORMAT_VERSION",
    "RECOMMENDED_EXTENSION",
    "export_subject",
    "export_subject_bytes",
    "import_subject",
]
