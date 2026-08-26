import json
from dataclasses import dataclass

import pytest

from scripts import context_manager, document_manager, llm_client


@dataclass
class FakeProvider:
    name: str = "mock"
    model: str = "mock-doc-v1"


PROCESS_DOCUMENT = """# 사례관리 과정기록지

## 기본정보

| 항목 | 내용 |
|---|---|
| 대상자명 | 홍길동 |
| 사례관리번호 | CASE-DOC |

## 과정기록

| 일시 | 접촉방법 | 접촉대상 | 내용 | 소요시간(분) |
|---|---|---|---|---:|
| 2026-08-01 | 방문 | 홍길동 | 초기상담 | [확인 필요] |
"""


def make_subject(tmp_path):
    subject = context_manager.create_subject("홍길동", "CASE-DOC", "김담당", root=tmp_path)
    (subject / "맥락.md").write_text(
        "# 현재 맥락\n\n2026-08-01 홍길동과 초기상담을 진행했다. 소요시간은 확인되지 않았다.\n",
        encoding="utf-8",
    )
    return subject


def test_prepare_uses_redacted_approved_context_without_saving(tmp_path, monkeypatch):
    subject = make_subject(tmp_path)
    captured = {}

    def fake_analyze(provider, text, instructions):
        captured["text"] = text
        captured["instructions"] = instructions
        assert "홍길동" not in text
        assert "김담당" not in text
        return PROCESS_DOCUMENT

    monkeypatch.setattr(llm_client, "analyze_text", fake_analyze)
    proposal = document_manager.prepare_document(subject, "과정기록지", FakeProvider())

    assert "홍길동" in proposal["제안문서"]
    assert proposal["서류제목"] == "사례관리 과정기록지"
    assert document_manager.list_saved_documents(subject) == []
    assert not (subject / "서류작성기록.jsonl").exists()
    assert "승인된 누적 맥락만 근거" in captured["instructions"]


def test_edit_and_save_document_proposal(tmp_path, monkeypatch):
    subject = make_subject(tmp_path)
    monkeypatch.setattr(llm_client, "analyze_text", lambda *args: PROCESS_DOCUMENT)
    proposal = document_manager.prepare_document(subject, "과정기록지", FakeProvider())
    edited = proposal["제안문서"].replace("초기상담", "초기상담 및 욕구 확인")

    destination = document_manager.save_document_proposal(subject, proposal, edited)

    assert destination.is_file()
    assert "초기상담 및 욕구 확인" in destination.read_text(encoding="utf-8")
    history = json.loads((subject / "서류작성기록.jsonl").read_text(encoding="utf-8"))
    assert history["결정"] == "수정 후 저장"
    assert history["파일명"] == destination.name


def test_reject_document_does_not_create_output(tmp_path, monkeypatch):
    subject = make_subject(tmp_path)
    monkeypatch.setattr(llm_client, "analyze_text", lambda *args: PROCESS_DOCUMENT)
    proposal = document_manager.prepare_document(subject, "과정기록지", FakeProvider())

    document_manager.reject_document_proposal(subject, proposal, "원문 보완 필요")

    assert document_manager.list_saved_documents(subject) == []
    history = json.loads((subject / "서류작성기록.jsonl").read_text(encoding="utf-8"))
    assert history["결정"] == "미저장"
    assert history["사유"] == "원문 보완 필요"


def test_unfilled_placeholder_is_rejected(tmp_path, monkeypatch):
    subject = make_subject(tmp_path)
    monkeypatch.setattr(
        llm_client,
        "analyze_text",
        lambda *args: PROCESS_DOCUMENT.replace("홍길동", "{{document_info.client_names}}"),
    )
    with pytest.raises(document_manager.DocumentError, match="자리표시자"):
        document_manager.prepare_document(subject, "과정기록지", FakeProvider())


def test_document_based_on_stale_context_cannot_be_saved(tmp_path, monkeypatch):
    subject = make_subject(tmp_path)
    monkeypatch.setattr(llm_client, "analyze_text", lambda *args: PROCESS_DOCUMENT)
    proposal = document_manager.prepare_document(subject, "과정기록지", FakeProvider())
    (subject / "맥락.md").write_text("# 최신 맥락\n\n다른 내용으로 갱신됨\n", encoding="utf-8")

    with pytest.raises(document_manager.DocumentError, match="맥락이 변경되었습니다"):
        document_manager.save_document_proposal(subject, proposal)

    assert document_manager.list_saved_documents(subject) == []


def test_free_document_requires_title_and_accepts_flexible_sections(tmp_path, monkeypatch):
    subject = make_subject(tmp_path)
    monkeypatch.setattr(llm_client, "analyze_text", lambda *args: "# 사례회의 요약\n\n## 논의\n\n확인된 사실")
    with pytest.raises(ValueError, match="제목"):
        document_manager.prepare_document(subject, "자유서류", FakeProvider())

    proposal = document_manager.prepare_document(
        subject, "자유서류", FakeProvider(), custom_title="사례회의 요약"
    )
    assert proposal["서류제목"] == "사례회의 요약"
    assert "## 논의" in proposal["제안문서"]

