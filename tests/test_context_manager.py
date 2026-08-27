import json
from dataclasses import dataclass

import pytest

from scripts import context_manager, llm_client, workflow_manager


@dataclass
class FakeProvider:
    name: str = "mock"
    model: str = "mock-v1"


def complete_context(detail: str) -> str:
    return f"""# 대상자 누적 맥락

## 기본정보
- 홍길동

## 주요 욕구·문제
- {detail}

## 개입 이력(연대기)
- 2026-01-02 초기상담

## 현재 개입방향 제안
- 주거 상태 확인

## 확인 필요·상충 정보
- [확인 필요]
"""


def test_create_list_update_and_history(tmp_path, monkeypatch):
    subject = context_manager.create_subject("홍길동", "CASE-001", "김복지", root=tmp_path)
    assert subject.name == "001(홍길동)"
    assert (subject / "원본자료").is_dir()
    assert context_manager.list_subjects(tmp_path) == [subject]

    captured = []

    def fake_analyze(provider, text, instructions):
        captured.append(text)
        assert "홍길동" not in text
        assert "김복지" not in text
        return complete_context("주거 불안")

    monkeypatch.setattr(llm_client, "analyze_text", fake_analyze)
    result = context_manager.update_context(
        subject,
        "2026-01-02 홍길동은 주거 불안을 호소함. 담당 김복지",
        "초기상담.txt",
        FakeProvider(),
    )

    assert "주거 불안" in result
    assert (subject / "맥락.md").read_text(encoding="utf-8") == result
    records = context_manager.read_history(subject)
    assert len(records) == 1
    assert records[0]["출처"] == "초기상담.txt"
    assert records[0]["제공자"] == "mock"

    monkeypatch.setattr(llm_client, "analyze_text", lambda *args: complete_context("주거 불안, 경제 어려움"))
    context_manager.update_context(subject, "경제 어려움 추가 확인", "상담2.txt", FakeProvider())
    assert len(context_manager.read_history(subject)) == 2
    assert "주거 불안, 경제 어려움" in context_manager.read_context(subject)
    assert len(captured) == 1


def test_invalid_model_output_keeps_previous_context(tmp_path, monkeypatch):
    subject = context_manager.create_subject("대상자", "CASE-002", root=tmp_path)
    previous = context_manager.read_context(subject)
    monkeypatch.setattr(llm_client, "analyze_text", lambda *args: "## 기본정보\n- 일부만 있음")

    with pytest.raises(context_manager.ContextError, match="필수 맥락 섹션"):
        context_manager.update_context(
            subject, "새 상담", "직접입력", FakeProvider(), context_style="구조형"
        )

    assert context_manager.read_context(subject) == previous.strip()
    assert context_manager.read_history(subject) == []


def test_free_context_accepts_natural_markdown_without_fixed_sections(tmp_path, monkeypatch):
    subject = context_manager.create_subject("자유형", "CASE-FREE", root=tmp_path)
    free_context = """# 요즘의 생활 흐름

당사자는 최근 동네 모임에 꾸준히 나가며 관계가 조금씩 넓어지고 있다.

### 다음에 함께 살펴볼 점

- [제안] 당사자가 편안하게 느끼는 관계의 조건을 더 들어본다.
"""
    monkeypatch.setattr(llm_client, "analyze_text", lambda *args: free_context)

    result = context_manager.update_context(
        subject, "동네 모임에 참석함", "자유 메모", FakeProvider(), context_style="자유형"
    )

    assert result == free_context
    assert not any(heading in result for heading in context_manager.REQUIRED_HEADINGS)
    assert context_manager.read_history(subject)[0]["맥락형식"] == "자유형"


def test_unknown_context_style_is_rejected(tmp_path, monkeypatch):
    subject = context_manager.create_subject("형식오류", "CASE-BAD", root=tmp_path)
    monkeypatch.setattr(llm_client, "analyze_text", lambda *args: "호출되면 안 됨")
    with pytest.raises(ValueError, match="맥락 형식"):
        context_manager.update_context(
            subject, "새 상담", "직접입력", FakeProvider(), context_style="임의형"
        )


def test_change_review_compares_old_and_new_and_is_saved(tmp_path, monkeypatch):
    subject = context_manager.create_subject(
        "변화검토",
        "CASE-CHANGE",
        extra_replacements={"홍길동": "사례인물"},
        root=tmp_path,
    )
    (subject / "맥락.md").write_text("# 현재 흐름\n\n홍길동은 조리 취업을 희망한다.\n", encoding="utf-8")
    review = """## 감지된 변화
- [목표 변화] 조리 취업에서 사무보조 교육으로 변경 의사를 밝힘.

## AI 제안
- [제안] 변경 목표와 돌봄 시간의 적합성을 함께 확인한다.

## 담당자 확인 질문
- 새 목표에 당사자가 동의했는가?
"""
    prompts = []

    def fake_analyze(provider, text, instructions):
        prompts.append((text, instructions))
        assert "홍길동" not in text
        if "변경 전 맥락과 새 자료를 비교" in instructions:
            return review
        return complete_context("취업 목표 변경")

    monkeypatch.setattr(llm_client, "analyze_text", fake_analyze)
    context_manager.update_context(
        subject,
        "홍길동은 사무보조 교육을 원한다고 말했다.",
        "목표변경.txt",
        FakeProvider(),
        generate_change_review=True,
    )

    assert len(prompts) == 2
    latest = context_manager.read_latest_change_review(subject)
    assert "목표 변화" in latest
    assert "자동 확정하지 않습니다" in latest
    reviews = context_manager.read_change_reviews(subject)
    assert len(reviews) == 1
    assert reviews[0]["출처"] == "목표변경.txt"
    assert "사무보조 교육" in reviews[0]["내용"]
    assert context_manager.read_history(subject)[0]["변화검토"] is True


def test_failed_context_update_does_not_publish_change_review(tmp_path, monkeypatch):
    subject = context_manager.create_subject("검토보호", "CASE-GUARD", root=tmp_path)
    responses = iter(["## 감지된 변화\n- 변화", "## 기본정보\n- 불완전"])
    monkeypatch.setattr(llm_client, "analyze_text", lambda *args: next(responses))

    with pytest.raises(context_manager.ContextError, match="필수 맥락 섹션"):
        context_manager.update_context(
            subject,
            "새 자료",
            "자료.txt",
            FakeProvider(),
            context_style="구조형",
            generate_change_review=True,
        )

    assert context_manager.read_latest_change_review(subject) == ""
    assert context_manager.read_change_reviews(subject) == []


def test_prepare_does_not_change_context_until_user_applies(tmp_path, monkeypatch):
    subject = context_manager.create_subject("승인대기", "CASE-APPROVE", root=tmp_path)
    previous = context_manager.read_context(subject)
    proposed = "# 자유 맥락\n\n당사자는 새 활동을 시작했다.\n"
    monkeypatch.setattr(llm_client, "analyze_text", lambda *args: proposed)

    proposal = context_manager.prepare_context_update(
        subject, "새 활동 시작", "상담.txt", FakeProvider(), context_style="자유형"
    )

    assert context_manager.read_context(subject) == previous
    assert context_manager.read_history(subject) == []
    assert proposal["제안맥락"] == proposed

    edited = proposed.replace("새 활동", "주 1회 새 활동")
    result = context_manager.apply_context_proposal(subject, proposal, edited)
    assert "주 1회 새 활동" in result
    assert "주 1회 새 활동" in context_manager.read_context(subject)
    assert context_manager.read_history(subject)[0]["결정"] == "수정 후 반영"
    decisions = [json.loads(line) for line in (subject / "제안결정이력.jsonl").read_text(encoding="utf-8").splitlines()]
    assert decisions[0]["결정"] == "수정 후 반영"


def test_reject_keeps_existing_context_and_records_decision(tmp_path, monkeypatch):
    subject = context_manager.create_subject("미반영", "CASE-REJECT", root=tmp_path)
    previous = context_manager.read_context(subject)
    monkeypatch.setattr(llm_client, "analyze_text", lambda *args: "# 제안 맥락\n\n반영하지 않을 내용")
    proposal = context_manager.prepare_context_update(subject, "새 자료", "자료.txt", FakeProvider())

    context_manager.reject_context_proposal(subject, proposal, "원문 재확인 필요")

    assert context_manager.read_context(subject) == previous
    assert context_manager.read_history(subject) == []
    decision = json.loads((subject / "제안결정이력.jsonl").read_text(encoding="utf-8"))
    assert decision["결정"] == "미반영"
    assert decision["사유"] == "원문 재확인 필요"


def test_stale_proposal_cannot_overwrite_newer_context(tmp_path, monkeypatch):
    subject = context_manager.create_subject("오래된제안", "CASE-STALE", root=tmp_path)
    monkeypatch.setattr(llm_client, "analyze_text", lambda *args: "# 오래된 제안\n\n내용")
    proposal = context_manager.prepare_context_update(subject, "자료", "자료.txt", FakeProvider())
    (subject / "맥락.md").write_text("# 다른 갱신\n\n이미 변경됨\n", encoding="utf-8")

    with pytest.raises(context_manager.ContextError, match="현재 맥락이 달라졌습니다"):
        context_manager.apply_context_proposal(subject, proposal)

    assert "이미 변경됨" in context_manager.read_context(subject)


def test_ask_redacts_context_and_restores_answer(tmp_path, monkeypatch):
    subject = context_manager.create_subject("홍길동", "CASE-003", root=tmp_path)
    (subject / "맥락.md").write_text(complete_context("연락처 010-1111-2222"), encoding="utf-8")
    workflow_manager.create_goal(subject, "홍길동의 식생활 안정", measure="주간 식사 횟수")

    def fake_answer(provider, context, question):
        assert "홍길동" not in context
        assert "010-1111-2222" not in context
        assert "주간 식사 횟수" in context
        assert "담당자_구조화_업무기록" in context
        token = next(value for value in context.split() if value.startswith("⟦CFM_") and "대상자명" in value)
        return f"{token}의 추가 정보는 [확인 필요]입니다."

    monkeypatch.setattr(llm_client, "answer_question", fake_answer)
    answer = context_manager.ask(subject, "홍길동의 다음 개입은?", FakeProvider())
    assert "홍길동의 추가 정보" in answer
    assert "[확인 필요]" in answer


def test_source_filename_does_not_escape_subject(tmp_path):
    subject = context_manager.create_subject("대상자", "CASE-004", root=tmp_path)
    saved = context_manager.save_source_file(subject, "../../상담?.txt", b"hello")
    second = context_manager.save_source_file(subject, "상담?.txt", b"world")
    assert saved.parent == subject / "원본자료"
    assert saved.name == "상담_.txt"
    assert second.name == "상담__2.txt"
    assert saved.read_bytes() == b"hello"


def test_list_source_files_returns_regular_files_newest_first(tmp_path):
    subject = context_manager.create_subject("대상자", "CASE-005", root=tmp_path)
    first = context_manager.save_source_file(subject, "첫자료.txt", b"first")
    second = context_manager.save_source_file(subject, "둘째자료.txt", b"second")
    first.touch()
    second.touch()

    listed = context_manager.list_source_files(subject)

    assert {path.name for path in listed} == {"첫자료.txt", "둘째자료.txt"}
    assert all(path.parent == subject / "원본자료" for path in listed)
