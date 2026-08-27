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


def test_consultation_text_keeps_fact_observation_and_next_action_separate():
    text = app._consultation_as_text(
        {
            "상담일시": "2026-08-27T14:00+09:00",
            "방식": "전화",
            "장소": "복지관",
            "참석자": ["대상자", "담당자"],
            "당사자발언": "식사를 자주 거른다고 말함",
            "확인사실": "이번 주 도시락 2회 수령",
            "담당자관찰": "목소리가 평소보다 작았음",
            "제공서비스": ["도시락 지원"],
            "합의내용": "다음 주 재확인",
            "다음행동": "지원기관에 제공 일정 확인",
            "기한": "2026-08-29",
            "다음상담일": "2026-09-03",
        }
    )

    assert "## 당사자 주요 발언" in text
    assert "## 확인된 사실" in text
    assert "## 담당자 관찰" in text
    assert "지원기관에 제공 일정 확인" in text


def test_diff_summary_counts_changes_and_review_markers():
    added, removed, needs_check, conflicts = app._diff_summary(
        "# 맥락\n기존 내용",
        "# 맥락\n새 내용 [확인 필요]\n[정보 상충: 확인 필요]",
    )

    assert added == 2
    assert removed == 1
    assert needs_check == 2
    assert conflicts == 1
