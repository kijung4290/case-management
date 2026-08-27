from __future__ import annotations

import hashlib
import io
import json
import stat
import zipfile
from pathlib import Path

import pytest

from scripts import backup_manager


PASSWORD = "correct-horse-battery-staple"


def _zip_info(name: str, *, mode: int | None = None) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = ((stat.S_IFREG | 0o600) if mode is None else mode) << 16
    return info


def _crafted_backup(
    relative_path: str,
    content: bytes,
    *,
    archive_name: str | None = None,
    digest: str | None = None,
    mode: int | None = None,
    subject_name: str = "001(client)",
) -> bytes:
    manifest = {
        "created_at": "2026-08-27T10:00:00+09:00",
        "files": [
            {
                "path": relative_path,
                "sha256": digest or hashlib.sha256(content).hexdigest(),
                "size": len(content),
            }
        ],
        "format": backup_manager.MANIFEST_FORMAT,
        "subject_name": subject_name,
        "version": backup_manager.FORMAT_VERSION,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            _zip_info(archive_name or f"files/{relative_path}", mode=mode), content
        )
        archive.writestr(
            _zip_info(backup_manager.MANIFEST_NAME),
            json.dumps(manifest, separators=(",", ":")).encode("utf-8"),
        )
    return backup_manager._encrypt_payload(buffer.getvalue(), PASSWORD)


def _make_subject(tmp_path: Path) -> Path:
    subject = tmp_path / "001(client)"
    (subject / "records").mkdir(parents=True)
    (subject / "subject.json").write_text(
        '{"case_number":"CASE-001"}', encoding="utf-8"
    )
    (subject / "records" / "context.md").write_text(
        "# Current context\n\nStable housing", encoding="utf-8"
    )
    return subject


def test_export_and_import_round_trip_with_manifest_and_exclusions(tmp_path):
    subject = _make_subject(tmp_path)
    (subject / ".env").write_text("SECRET=must-not-leave-device", encoding="utf-8")
    (subject / ".env.production").write_text("TOKEN=also-secret", encoding="utf-8")
    (subject / "working.tmp").write_text("temporary", encoding="utf-8")
    (subject / "note~").write_text("editor backup", encoding="utf-8")
    (subject / "~$open.docx").write_bytes(b"office lock")
    (subject / "__pycache__").mkdir()
    (subject / "__pycache__" / "module.pyc").write_bytes(b"cache")
    (subject / "cache").mkdir()
    (subject / "cache" / "result.txt").write_text("cache", encoding="utf-8")

    backup_path = tmp_path / "exports" / "client.cmbak"
    exported = backup_manager.export_subject(subject, backup_path, PASSWORD)

    assert backup_path.is_file()
    assert exported["event"] == "subject_backup_exported"
    assert exported["format_version"] == 1
    assert exported["recommended_extension"] == ".cmbak"
    assert exported["file_count"] == 2
    assert exported["excluded_item_count"] == 7
    assert {entry["path"] for entry in exported["files"]} == {
        "records/context.md",
        "subject.json",
    }
    assert all(len(entry["sha256"]) == 64 for entry in exported["files"])
    assert exported["archive_sha256"] == hashlib.sha256(backup_path.read_bytes()).hexdigest()

    restored_root = tmp_path / "restored"
    imported = backup_manager.import_subject(
        backup_path, restored_root, PASSWORD, on_conflict="error"
    )
    restored = Path(imported["destination_path"])

    assert imported["event"] == "subject_backup_imported"
    assert imported["renamed"] is False
    assert imported["file_count"] == 2
    assert (restored / "subject.json").read_bytes() == (subject / "subject.json").read_bytes()
    assert (restored / "records" / "context.md").read_bytes() == (
        subject / "records" / "context.md"
    ).read_bytes()
    assert not (restored / ".env").exists()
    assert not (restored / "__pycache__").exists()
    assert not (restored / "cache").exists()
    assert not any(path.name.endswith(".tmp") for path in restored.rglob("*"))


def test_export_bytes_has_no_plaintext_subject_content(tmp_path):
    subject = _make_subject(tmp_path)
    secret_text = "highly-sensitive-case-note-8257"
    (subject / "records" / "private.txt").write_text(secret_text, encoding="utf-8")

    encrypted, metadata = backup_manager.export_subject_bytes(subject, PASSWORD)

    assert encrypted.startswith(b"CMBACKUP")
    assert secret_text.encode("utf-8") not in encrypted
    assert metadata["file_count"] == 3


def test_wrong_password_does_not_create_subject_and_does_not_echo_password(tmp_path):
    subject = _make_subject(tmp_path)
    encrypted, _ = backup_manager.export_subject_bytes(subject, PASSWORD)
    destination = tmp_path / "restored"
    wrong_password = "this-password-is-wrong"

    with pytest.raises(backup_manager.BackupAuthenticationError) as captured:
        backup_manager.import_subject(encrypted, destination, wrong_password)

    assert wrong_password not in str(captured.value)
    assert not destination.exists()


def test_ciphertext_tampering_is_rejected_before_restore(tmp_path):
    subject = _make_subject(tmp_path)
    encrypted, _ = backup_manager.export_subject_bytes(subject, PASSWORD)
    tampered = bytearray(encrypted)
    tampered[-1] ^= 0x01

    with pytest.raises(backup_manager.BackupAuthenticationError, match="변조"):
        backup_manager.import_subject(tampered, tmp_path / "restored", PASSWORD)

    assert not (tmp_path / "restored").exists()


@pytest.mark.parametrize(
    ("relative_path", "archive_name"),
    [
        ("../outside.txt", "files/../outside.txt"),
        ("absolute.txt", "/absolute.txt"),
        ("drive.txt", "C:/outside.txt"),
    ],
)
def test_path_attacks_are_rejected_without_writing_outside(
    tmp_path, relative_path, archive_name
):
    crafted = _crafted_backup(
        relative_path,
        b"attack",
        archive_name=archive_name,
    )
    restored_root = tmp_path / "restored"

    with pytest.raises(backup_manager.BackupSecurityError, match="경로"):
        backup_manager.import_subject(crafted, restored_root, PASSWORD)

    assert not (tmp_path / "outside.txt").exists()
    if restored_root.exists():
        assert list(restored_root.iterdir()) == []


def test_windows_separator_is_rejected_by_path_validator():
    with pytest.raises(backup_manager.BackupSecurityError, match="경로"):
        backup_manager._validate_relative_path(r"nested\outside.txt")


def test_zip_symlink_is_rejected(tmp_path):
    crafted = _crafted_backup(
        "link.txt",
        b"../../outside.txt",
        mode=stat.S_IFLNK | 0o777,
    )

    with pytest.raises(backup_manager.BackupSecurityError, match="심볼릭 링크"):
        backup_manager.import_subject(crafted, tmp_path / "restored", PASSWORD)

    assert not (tmp_path / "restored" / "001(client)").exists()


def test_high_compression_ratio_is_rejected(tmp_path):
    crafted = _crafted_backup("huge.txt", b"A" * (128 * 1024))

    with pytest.raises(backup_manager.BackupSecurityError, match="과도하게 압축"):
        backup_manager.import_subject(crafted, tmp_path / "restored", PASSWORD)

    assert not (tmp_path / "restored" / "001(client)").exists()


def test_manifest_hash_mismatch_is_rejected_atomically(tmp_path):
    crafted = _crafted_backup("context.md", b"authentic bytes", digest="0" * 64)
    restored_root = tmp_path / "restored"

    with pytest.raises(backup_manager.BackupSecurityError, match="무결성"):
        backup_manager.import_subject(crafted, restored_root, PASSWORD)

    assert not (restored_root / "001(client)").exists()
    assert list(restored_root.glob(".cm-import-*")) == []


def test_existing_subject_is_never_overwritten_and_rename_policy_is_explicit(tmp_path):
    source = _make_subject(tmp_path / "source")
    encrypted, _ = backup_manager.export_subject_bytes(source, PASSWORD)
    destination_root = tmp_path / "subjects"
    existing = destination_root / source.name
    existing.mkdir(parents=True)
    marker = existing / "keep.txt"
    marker.write_text("do not overwrite", encoding="utf-8")

    with pytest.raises(backup_manager.BackupConflictError, match="덮어쓰지"):
        backup_manager.import_subject(encrypted, destination_root, PASSWORD)

    assert marker.read_text(encoding="utf-8") == "do not overwrite"
    imported = backup_manager.import_subject(
        encrypted, destination_root, PASSWORD, on_conflict="rename"
    )
    renamed = Path(imported["destination_path"])
    assert imported["renamed"] is True
    assert renamed.name == "001(client)_가져옴_2"
    assert (renamed / "subject.json").is_file()
    assert marker.read_text(encoding="utf-8") == "do not overwrite"


def test_manifest_size_limit_is_enforced_against_declared_content(tmp_path, monkeypatch):
    crafted = _crafted_backup("large.dat", b"not actually very large")
    monkeypatch.setattr(backup_manager, "MAX_TOTAL_UNCOMPRESSED_BYTES", 8)

    with pytest.raises(backup_manager.BackupSecurityError, match="압축 해제 크기"):
        backup_manager.import_subject(crafted, tmp_path / "restored", PASSWORD)


def test_export_rejects_symlink_when_supported(tmp_path):
    subject = _make_subject(tmp_path)
    link = subject / "records" / "linked.txt"
    try:
        link.symlink_to(subject / "subject.json")
    except (OSError, NotImplementedError):
        pytest.skip("이 환경에서는 테스트용 심볼릭 링크를 만들 수 없습니다.")

    with pytest.raises(backup_manager.BackupSecurityError, match="심볼릭 링크"):
        backup_manager.export_subject_bytes(subject, PASSWORD)


def test_backup_destination_inside_subject_is_rejected(tmp_path):
    subject = _make_subject(tmp_path)

    with pytest.raises(backup_manager.BackupSecurityError, match="폴더 밖"):
        backup_manager.export_subject(subject, subject / "unsafe.cmbak", PASSWORD)


def test_export_requires_reasonable_password_length(tmp_path):
    subject = _make_subject(tmp_path)

    with pytest.raises(ValueError, match="10자 이상"):
        backup_manager.export_subject_bytes(subject, "short")
