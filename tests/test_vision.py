from pathlib import Path

import fitz

from scripts import llm_client, vision


class FakeProvider:
    name = "mock"
    model = "vision-mock"


def test_scanned_pdf_is_rasterized_page_by_page(tmp_path, monkeypatch):
    pdf_path = tmp_path / "scan.pdf"
    document = fitz.open()
    document.new_page()
    document.new_page()
    document.save(pdf_path)
    document.close()
    calls = []

    def fake_analyze(provider, image_bytes, instructions, mime_type):
        calls.append((image_bytes, instructions, mime_type))
        return f"전사 {len(calls)}"

    monkeypatch.setattr(llm_client, "analyze_image", fake_analyze)
    result = vision.extract_scanned_pdf(pdf_path, FakeProvider())
    assert len(calls) == 2
    assert all(data.startswith(b"\x89PNG") for data, _, _ in calls)
    assert "## PDF 1쪽" in result
    assert "## PDF 2쪽" in result


def test_effectively_empty_ignores_whitespace():
    assert vision.is_effectively_empty(" \n\t 짧음")
    assert not vision.is_effectively_empty("가" * 40)

