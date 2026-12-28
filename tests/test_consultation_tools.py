"""가상 자료로 전사문, 상담 저장, 기간 집계, 로컬 처리 경계를 확인한다."""

from datetime import date, timedelta
import json

import pytest

from scripts import consultation_tools as tools, context_manager, llm_client, workflow_manager as workflow


@pytest.fixture
def subject(tmp_path):
    return context_manager.create_subject("가상 대상자", "TEST", root=tmp_path)


@pytest.mark.parametrize("heading", ["", "## "])
def test_sorinote_export_keeps_only_transcript(heading):
    data = f"\ufeff가상 상담\n\n메모\n[00:01] 메모\n\n{heading}핵심 구간\n- [00:01] 중복\n\n{heading}전사문\r\n[00:01] 가상: 원문  \r\n[01:02:03] 다음 발언\n"
    speeches = tools.parse_transcript(data.encode())
    assert [s.quote() for s in speeches] == ["[00:01] 가상: 원문", "[01:02:03] 다음 발언"]
    assert speeches[0].speaker == "가상"


def test_multiline_srt_and_pasted_text():
    data = b"1\r\n00:01:02,100 --> 00:01:04,050\r\nA: first\r\nsecond\r\n\r\n2\r\n00:01:06,000 --> 00:01:08,000\r\nlast"
    assert [s.quote() for s in tools.parse_transcript(data)] == ["[00:01:02] A: first second", "[00:01:06] last"]
    assert tools.parse_transcript("일반 텍스트".encode())[0].quote() == "일반 텍스트"


@pytest.mark.parametrize("data", [b"", b"\xff", b"1\x00", b"x" * (tools.MAX_BYTES + 1), b"00 --> 20"],
                         ids=["empty", "encoding", "binary", "oversize", "broken-srt"])
def test_bad_inputs(data):
    with pytest.raises(ValueError):
        tools.parse_transcript(data)


def test_only_verified_quote_numbers_returned(monkeypatch):
    rows = tools.parse_transcript(b"first\nsecond\nthird")
    monkeypatch.setattr(llm_client, "local_text", lambda *a, **k: '{"pick":[3,0,3,-1,45,"2",true]}')
    assert tools.suggest_quotes(rows, llm_client.get_provider("ollama")) == [2]


def test_ollama_connection_rejects_redirect_and_external_provider(monkeypatch):
    calls = []

    class Connection:
        status = 307

        def __init__(self, host, port, **kw):
            calls.append((host, port))

        def request(self, method, path, body, headers):
            assert json.loads(body)["stream"] is False
            assert (method, path) == ("POST", "/api/chat")

        def getresponse(self):
            return self

        def close(self):
            pass

    monkeypatch.setattr(llm_client.http.client, "HTTPConnection", Connection)
    with pytest.raises(llm_client.LLMError):
        llm_client.local_text(llm_client.get_provider("ollama"), "가상", "질문")
    with pytest.raises(llm_client.LLMError):
        llm_client.local_text(llm_client.Provider("openai", None, "other"), "가상", "질문")
    with pytest.raises(llm_client.LLMError):
        llm_client.analyze_image(llm_client.get_provider("ollama"), b"fake", "질문")
    assert calls == [("127.0.0.1", 11434)]


def test_late_entry_does_not_change_dashboard_schedule(subject):
    newest = workflow.add_consultation(subject, {"상담일시": "2026-10-12T14:00", "방식": "내방", "다음상담일": "2026-10-14"})
    old = workflow.add_consultation(subject, {"상담일시": "2026-10-02T09:00", "방식": "방문"})
    assert workflow.list_consultations(subject) == [newest, old]
    assert workflow.list_consultations(subject, newest_first=True, limit=1) == [newest]
    today = workflow.build_dashboard(subject.parent, today="2026-10-14")["today"]
    assert len(today) == 1 and today[0]["item_type"] == "consultation"


def test_retry_after_partial_write_registers_only_one_action(subject, monkeypatch):
    record = {"상담일시": "2026-10-01T12:00", "방식": "전화", "다음행동": "일정 확인"}
    def fail(*args, **kwargs):
        raise workflow.WorkflowError("가상 오류")

    with monkeypatch.context() as patch:
        patch.setattr(workflow, "create_action", fail)
        with pytest.raises(workflow.WorkflowError, match="상담은 저장"):
            workflow.save_consultation_and_action(subject, record)
    saved = workflow.save_consultation_and_action(subject, record)
    with pytest.raises(ValueError, match="이미"):
        workflow.save_consultation_and_action(subject, record)
    assert workflow.list_consultations(subject) == [saved]
    assert [a["source_consultation_id"] for a in workflow.list_actions(subject)] == [saved["id"]]


def test_reject_blank_and_oversized_action_before_write(subject):
    for title in ["", "가" * 501]:
        with pytest.raises(ValueError):
            workflow.save_consultation_and_action(subject, {"상담일시": "2026-12-27", "방식": "방문", "다음행동": title})
    assert not workflow.list_consultations(subject)


@pytest.mark.parametrize("days", [30, 90, 180, 365])
def test_period_boundaries_and_counts(days):
    end = date(2026, 1, 2)
    def at(offset):
        return (end - timedelta(days=offset)).isoformat()

    records = [{"상담일시": at(n), "제공서비스": ["가", "나"]} for n in [-1, 0, days-1, days, days*2-1, days*2]]
    report = tools.activity(records, [{"status": "completed", "completed_at": at(1)}, {"status": "pending"}], end, days)
    assert report["current"] == {"상담": 2, "서비스 기록": 2, "행동 완료": 1}
    assert report["prior"] == {"상담": 2, "서비스 기록": 2, "행동 완료": 0}
    assert sum(row["상담"] for row in report["groups"]) == 2


@pytest.mark.parametrize("style", ["자유형", "구조형"])
def test_local_proposal_uses_only_input_and_requires_review(subject, monkeypatch, style):
    path = subject / context_manager.CONTEXT_FILE
    path.write_text("이전 기록의 약속", encoding="utf-8")
    monkeypatch.setattr(llm_client, "local_text",
                        lambda *a, **k: '{"recent":[2,999],"prior":[1],"fabricated":"없는 말"}')
    proposal = context_manager.prepare_context_update(
        subject, "\n".join(f"가상 발언 {n}" for n in range(1, 8)), "연습",
        llm_client.get_provider("ollama"), context_style=style, generate_change_review=True,
    )
    assert "가상 발언 2" in proposal["제안맥락"] and "가상 발언 3" not in proposal["제안맥락"]
    assert "이전 기록의 약속" in proposal["변화검토"]
    assert "없는 말" not in proposal["제안맥락"]
    assert path.read_text(encoding="utf-8") == "이전 기록의 약속"
    assert not context_manager.read_history(subject)


def test_ui_isolates_subjects_and_keeps_record_after_ai_error(subject, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setattr(context_manager, "SUBJECT_ROOT", subject.parent)
    other = context_manager.create_subject("연습용 B", "DEMO-B", root=subject.parent)

    def offline(*args, **kwargs):
        raise llm_client.LLMError("가상 연결 실패")

    monkeypatch.setattr(llm_client, "local_text", offline)
    path = context_manager.PROJECT_ROOT / "app.py"
    page = AppTest.from_file(str(path), default_timeout=30).run()
    page.radio(key="main_nav").set_value("대상자 기록").run()
    assert not page.exception and page.selectbox(key="ai_choice").value == "ollama"
    key = f"consult_{subject.name}_0_"
    page.text_area(key=key+"words").set_value("가상 발언")
    page.text_input(key=key+"action").set_value("가상 일정 안내")
    page.checkbox(key=key+"analyze_ollama").check()
    page.button(key=key+"save").click().run()
    assert not page.exception
    assert any("가상 연결 실패" in w.value for w in page.warning)
    assert workflow.list_consultations(subject)[0]["당사자발언"] == "가상 발언"
    assert len(workflow.list_actions(subject)) == 1
    page.text_area(key=f"consult_{subject.name}_1_words").set_value("미저장 발언").run()
    next(s for s in page.selectbox if s.label == "현재 대상자").set_value(other).run()
    assert not page.exception
    assert not page.text_area(key=f"consult_{other.name}_0_words").value
    assert not workflow.list_consultations(other)
