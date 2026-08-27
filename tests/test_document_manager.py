import json
from dataclasses import dataclass
from io import BytesIO

import pytest
from docx import Document

from scripts import context_manager, document_manager, llm_client, workflow_manager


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


MEETING_DOCUMENT = """# 사례회의 요약서

## 기본정보

회의일시는 [확인 필요]입니다.

## 확인된 사실

- 2026-08-01 초기상담을 진행했다.

## 진행 현황

현재 상태를 파악하고 있다.

## 회의 논의사항

지원 방향 논의가 필요하다.

## 제안

- [제안] 다음 상담에서 요구를 확인한다.

## 확인 필요

- [확인 필요] 상담 소요시간

## 결정 및 후속조치

회의에서 확정된 사항은 없다.
"""


HANDOVER_DOCUMENT = """# 담당자 인수인계서

## 기본정보

사례관리번호: CASE-DOC

## 확인된 사실

- 2026-08-01 초기상담을 진행했다.

## 진행 중 목표·서비스

진행 중인 서비스는 [확인 필요]이다.

## 미완료 업무 및 일정

확인된 미완료 업무는 없다.

## 제안

- [제안] 첫 인수 상담에서 현재 욕구를 재확인한다.

## 확인 필요

- [확인 필요] 인수자

## 인수인계 확인

인수인계 서명은 빈칸으로 둔다.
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
    assert "승인된 누적 맥락과 담당자가 직접 저장한 구조화 업무기록만 근거" in captured["instructions"]


def test_prepare_includes_redacted_structured_work_records(tmp_path, monkeypatch):
    subject = make_subject(tmp_path)
    workflow_manager.create_goal(
        subject,
        "홍길동의 주 5회 식사",
        measure="식사 횟수",
        target="주 5회",
        evidence="김담당 상담기록",
    )
    captured = {}

    def fake_analyze(provider, text, instructions):
        captured["text"] = text
        assert "홍길동" not in text
        assert "김담당" not in text
        return PROCESS_DOCUMENT

    monkeypatch.setattr(llm_client, "analyze_text", fake_analyze)
    document_manager.prepare_document(subject, "과정기록지", FakeProvider())

    assert "담당자_구조화_업무기록" in captured["text"]
    assert "식사 횟수" in captured["text"]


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


def test_document_based_on_stale_workflow_records_cannot_be_saved(tmp_path, monkeypatch):
    subject = make_subject(tmp_path)
    monkeypatch.setattr(llm_client, "analyze_text", lambda *args: PROCESS_DOCUMENT)
    proposal = document_manager.prepare_document(subject, "과정기록지", FakeProvider())
    workflow_manager.create_action(subject, "새로 추가된 다음 행동", "2026-08-30")

    with pytest.raises(document_manager.DocumentError, match="기록이 변경되었습니다"):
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


@pytest.mark.parametrize(
    ("document_type", "generated", "expected_title"),
    [
        ("사례회의 요약서", MEETING_DOCUMENT, "사례회의 요약서"),
        ("담당자 인수인계서", HANDOVER_DOCUMENT, "담당자 인수인계서"),
    ],
)
def test_prepare_new_document_types_separates_fact_proposal_and_confirmation(
    tmp_path, monkeypatch, document_type, generated, expected_title
):
    subject = make_subject(tmp_path)
    captured = {}

    def fake_analyze(provider, text, instructions):
        captured["text"] = text
        return generated

    monkeypatch.setattr(llm_client, "analyze_text", fake_analyze)
    proposal = document_manager.prepare_document(subject, document_type, FakeProvider())

    assert proposal["서류제목"] == expected_title
    assert "## 확인된 사실" in proposal["제안문서"]
    assert "## 제안" in proposal["제안문서"]
    assert "## 확인 필요" in proposal["제안문서"]
    assert "## 확인된 사실" in captured["text"]


def test_new_document_type_rejects_missing_required_classification_section(tmp_path, monkeypatch):
    subject = make_subject(tmp_path)
    without_confirmation = MEETING_DOCUMENT.replace(
        "## 확인 필요\n\n- [확인 필요] 상담 소요시간\n\n",
        "",
    )
    monkeypatch.setattr(llm_client, "analyze_text", lambda *args: without_confirmation)

    with pytest.raises(document_manager.DocumentError, match="## 확인 필요"):
        document_manager.prepare_document(subject, "사례회의 요약서", FakeProvider())


def test_required_heading_must_be_an_actual_markdown_heading(tmp_path, monkeypatch):
    subject = make_subject(tmp_path)
    generated = MEETING_DOCUMENT.replace("## 제안\n", "문서에 ## 제안이라는 문구만 있다.\n")
    monkeypatch.setattr(llm_client, "analyze_text", lambda *args: generated)

    with pytest.raises(document_manager.DocumentError, match="## 제안"):
        document_manager.prepare_document(subject, "사례회의 요약서", FakeProvider())


def test_export_saved_markdown_to_docx_bytes_without_changing_source(tmp_path, monkeypatch):
    subject = make_subject(tmp_path)
    markdown = PROCESS_DOCUMENT + """

### 후속 사항

담당자가 **확인한 사실**입니다.

- 첫 번째 항목
- [제안] 두 번째 항목

1. 우선 확인
2. 다음 조치
"""
    monkeypatch.setattr(llm_client, "analyze_text", lambda *args: markdown)
    proposal = document_manager.prepare_document(subject, "과정기록지", FakeProvider())
    source = document_manager.save_document_proposal(subject, proposal)
    original = source.read_bytes()

    exported = document_manager.export_document_to_docx(subject, source)

    assert exported.startswith(b"PK")
    assert source.read_bytes() == original
    docx = Document(BytesIO(exported))
    paragraphs = [paragraph.text for paragraph in docx.paragraphs]
    assert "사례관리 과정기록지" in paragraphs
    assert "담당자가 확인한 사실입니다." in paragraphs
    assert "첫 번째 항목" in paragraphs
    assert "우선 확인" in paragraphs
    assert docx.tables[0].cell(0, 0).text == "항목"
    assert docx.tables[0].cell(1, 1).text == "홍길동"


def test_export_accepts_saved_filename_relative_to_document_folder(tmp_path, monkeypatch):
    subject = make_subject(tmp_path)
    monkeypatch.setattr(llm_client, "analyze_text", lambda *args: PROCESS_DOCUMENT)
    proposal = document_manager.prepare_document(subject, "과정기록지", FakeProvider())
    source = document_manager.save_document_proposal(subject, proposal)

    exported = document_manager.export_document_to_docx(subject, source.name)

    assert exported.startswith(b"PK")


def test_export_rejects_path_escape_and_non_markdown_files(tmp_path):
    subject = make_subject(tmp_path)
    output_dir = subject / document_manager.DOCUMENT_DIR
    output_dir.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("# 외부 파일\n", encoding="utf-8")
    not_markdown = output_dir / "document.txt"
    not_markdown.write_text("# 텍스트\n", encoding="utf-8")

    with pytest.raises(document_manager.DocumentError, match="작성서류 폴더"):
        document_manager.export_document_to_docx(subject, outside)
    with pytest.raises(document_manager.DocumentError, match="파일명만"):
        document_manager.export_document_to_docx(subject, "../outside.md")
    with pytest.raises(document_manager.DocumentError, match="Markdown 파일만"):
        document_manager.export_document_to_docx(subject, not_markdown)


def test_unsafe_proposal_title_cannot_escape_document_folder(tmp_path, monkeypatch):
    subject = make_subject(tmp_path)
    monkeypatch.setattr(llm_client, "analyze_text", lambda *args: PROCESS_DOCUMENT)
    proposal = document_manager.prepare_document(subject, "과정기록지", FakeProvider())
    proposal["서류제목"] = "../../위험:문서"

    destination = document_manager.save_document_proposal(subject, proposal)

    assert destination.parent == subject / document_manager.DOCUMENT_DIR
    assert ".." not in destination.name
    assert "/" not in destination.name
    assert ":" not in destination.name
