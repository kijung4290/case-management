from pathlib import Path

import app


def test_text_file_uses_local_extractor(tmp_path):
    path = tmp_path / "상담.txt"
    path.write_text("2026-08-26 상담 내용", encoding="utf-8")
    text, warnings, route = app.process_saved_file(path, object())
    assert "상담 내용" in text
    assert warnings == []
    assert route == "로컬 텍스트 추출"


def test_upload_extensions_include_documents_and_images():
    assert {"pdf", "docx", "hwpx", "hwp", "jpg", "png"} <= set(app.UPLOAD_EXTENSIONS)

