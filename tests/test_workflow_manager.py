import json
from datetime import date, datetime

import pytest

from scripts import workflow_manager as workflow


def make_subject(root, folder_name="001(김사례)", **overrides):
    folder = root / folder_name
    folder.mkdir()
    info = {
        "대상자이름": "김사례",
        "사례관리번호": "CASE-001",
        "담당자": "박담당",
        "비식별화추가치환": {"가족이름": "가족1"},
        "생성시각": "2026-01-01T09:00:00+09:00",
        **overrides,
    }
    (folder / workflow.INFO_FILE).write_text(
        json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return folder


def consultation_record(**overrides):
    return {
        "상담일시": "2026-08-25T14:30:00+09:00",
        "방식": "전화",
        "장소": "사무실",
        "참석자": ["당사자", "담당자"],
        "당사자발언": "식사를 잘 챙기고 싶다고 말함.",
        "확인사실": "주 3회 식사 확인.",
        "담당자관찰": "대화에 안정적으로 참여함.",
        "제공서비스": ["식사지원 안내"],
        "합의내용": "지원 가능 여부를 확인하기로 함.",
        "다음행동": "지원기관에 연락",
        "기한": "2026-08-27",
        "다음상담일": "2026-09-02",
        **overrides,
    }


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_subject_info_update_is_allowlisted_audited_and_preserves_existing_fields(tmp_path):
    subject = make_subject(tmp_path)

    result = workflow.update_subject_info(
        subject,
        manager="  이담당  ",
        status="점검",
        important=True,
        case_number="CASE-001-A",
    )

    assert result["담당자"] == "이담당"
    assert result["사례상태"] == "점검"
    assert result["중요표시"] is True
    assert result["비식별화추가치환"] == {"가족이름": "가족1"}
    assert workflow.load_subject_info(subject) == result
    history = read_jsonl(subject / workflow.SUBJECT_INFO_HISTORY_FILE)
    assert len(history) == 1
    assert history[0]["changes"]["담당자"] == {"before": "박담당", "after": "이담당"}

    # 같은 값은 실제 변경이 아니므로 이력을 부풀리지 않는다.
    unchanged = workflow.update_subject_info(subject, manager="이담당")
    assert unchanged == result
    assert len(read_jsonl(subject / workflow.SUBJECT_INFO_HISTORY_FILE)) == 1


@pytest.mark.parametrize("bad_status", ["삭제", "", "임의상태"])
def test_subject_info_rejects_unknown_status_without_changing_file(tmp_path, bad_status):
    subject = make_subject(tmp_path)
    before = (subject / workflow.INFO_FILE).read_bytes()

    with pytest.raises(ValueError, match="상태"):
        workflow.update_subject_info(subject, status=bad_status)

    assert (subject / workflow.INFO_FILE).read_bytes() == before
    assert not (subject / workflow.SUBJECT_INFO_HISTORY_FILE).exists()


def test_archive_is_logical_and_keeps_all_subject_files(tmp_path):
    subject = make_subject(tmp_path)
    marker = subject / "원본자료.txt"
    marker.write_text("보존할 자료", encoding="utf-8")

    result = workflow.archive_subject(subject, status="종결", reason="당사자와 합의함")

    assert subject.is_dir()
    assert marker.read_text(encoding="utf-8") == "보존할 자료"
    assert result["사례상태"] == "종결"
    assert result["종결보관사유"] == "당사자와 합의함"
    assert workflow.list_subjects(tmp_path) == []
    assert workflow.list_subjects(tmp_path, include_archived=True) == [subject.resolve()]


def test_subject_info_atomic_replace_failure_keeps_original(tmp_path, monkeypatch):
    subject = make_subject(tmp_path)
    before = (subject / workflow.INFO_FILE).read_bytes()

    def fail_replace(*_args):
        raise OSError("디스크 오류")

    monkeypatch.setattr(workflow.os, "replace", fail_replace)
    with pytest.raises(workflow.WorkflowError, match="저장"):
        workflow.update_subject_info(subject, manager="새 담당자")

    assert (subject / workflow.INFO_FILE).read_bytes() == before
    assert list(subject.glob(f".{workflow.INFO_FILE}.*.tmp")) == []


def test_structured_consultations_are_append_only_and_accept_english_aliases(tmp_path):
    subject = make_subject(tmp_path)
    first = workflow.add_consultation(subject, consultation_record())
    second = workflow.add_consultation(
        subject,
        {
            "consulted_at": datetime(2026, 8, 26, 10, 0),
            "method": "방문",
            "place": "대상자 가정",
            "attendees": "당사자",
            "client_statement": "어제보다 편안하다고 말함.",
            "confirmed_facts": "식사 1회 확인.",
            "worker_observation": "특이사항 없음.",
            "services_provided": ["식료품 전달"],
            "agreement": "다음 주 확인.",
            "next_action": "",
            "due_date": "",
            "next_consultation_date": date(2026, 9, 3),
        },
    )

    records = workflow.list_consultations(subject)
    assert [item["id"] for item in records] == [first["id"], second["id"]]
    assert records[0]["참석자"] == ["당사자", "담당자"]
    assert records[1]["참석자"] == ["당사자"]
    assert records[1]["상담일시"] == "2026-08-26T10:00:00"
    assert records[1]["다음상담일"] == "2026-09-03"
    assert workflow.list_consultations(subject, limit=1, newest_first=True) == [second]
    assert len(read_jsonl(subject / workflow.CONSULTATION_FILE)) == 2


def test_consultation_validation_does_not_append_invalid_record(tmp_path):
    subject = make_subject(tmp_path)
    with pytest.raises(ValueError, match="방식"):
        workflow.add_consultation(subject, consultation_record(**{"방식": "텔레파시"}))
    with pytest.raises(ValueError, match="다음 행동"):
        workflow.add_consultation(subject, consultation_record(**{"다음행동": "", "기한": "2026-08-30"}))
    with pytest.raises(ValueError, match="지원하지 않는"):
        workflow.add_consultation(subject, {**consultation_record(), "임의항목": "값"})
    assert not (subject / workflow.CONSULTATION_FILE).exists()


def test_action_lifecycle_is_derived_from_append_only_audit(tmp_path):
    subject = make_subject(tmp_path)
    consultation = workflow.add_consultation(subject, consultation_record())
    action = workflow.create_action(
        subject,
        "주거복지센비스 연계 확인",
        "2026-08-27",
        assignee="박담당",
        source_consultation_id=consultation["id"],
    )
    postponed = workflow.postpone_action(
        subject, action["id"], "2026-08-30", reason="연계기관 담당자 휴가"
    )
    completed = workflow.complete_action(
        subject,
        action["id"],
        completed_at="2026-08-29T16:00:00+09:00",
        note="연계 확인 완료",
    )

    assert action["status"] == "pending"
    assert postponed["due_date"] == "2026-08-30"
    assert postponed["postponements"][0]["from"] == "2026-08-27"
    assert completed["status"] == "completed"
    assert completed["completed_at"] == "2026-08-29T16:00:00+09:00"
    assert completed["event_count"] == 3
    assert workflow.list_actions(subject, status="pending") == []
    assert workflow.list_actions(subject, status="completed")[0]["id"] == action["id"]
    events = workflow.list_action_history(subject, action["id"])
    assert [event["event_type"] for event in events] == ["created", "postponed", "completed"]


def test_actions_reject_invalid_transitions_and_unknown_references(tmp_path):
    subject = make_subject(tmp_path)
    with pytest.raises(ValueError, match="상담기록"):
        workflow.create_action(subject, "연락", source_consultation_id="a" * 32)

    action = workflow.create_action(subject, "연락", "2026-08-27")
    with pytest.raises(ValueError, match="늦어야"):
        workflow.postpone_action(subject, action["id"], "2026-08-26")
    workflow.complete_action(subject, action["id"])
    with pytest.raises(ValueError, match="이미 완료"):
        workflow.complete_action(subject, action["id"])
    with pytest.raises(ValueError, match="연기"):
        workflow.postpone_action(subject, action["id"], "2026-09-01")


def test_corrupt_audit_is_reported_and_never_overwritten(tmp_path):
    subject = make_subject(tmp_path)
    audit = subject / workflow.ACTION_HISTORY_FILE
    audit.write_text('{"broken":\n', encoding="utf-8")
    before = audit.read_bytes()

    with pytest.raises(workflow.WorkflowError, match="손상"):
        workflow.create_action(subject, "연락", "2026-08-27")

    assert audit.read_bytes() == before


def test_goal_create_update_and_status_change_keep_full_history(tmp_path):
    subject = make_subject(tmp_path)
    goal = workflow.create_goal(
        subject,
        "안정적인 식생활 유지",
        measure="주간 규칙적 식사 횟수",
        baseline="주 2회",
        target="주 5회",
        review_date="2026-09-30",
        status="진행 중",
    )
    updated = workflow.update_goal(subject, goal["id"], target="주 6회", evidence="8월 상담기록")
    finished = workflow.set_goal_status(subject, goal["id"], "달성", note="당사자와 확인")

    assert updated["target"] == "주 6회"
    assert finished["status"] == "달성"
    assert finished["status_note"] == "당사자와 확인"
    assert finished["event_count"] == 3
    assert workflow.list_goals(subject, status="달성") == [finished]
    events = read_jsonl(subject / workflow.GOAL_HISTORY_FILE)
    assert [event["event_type"] for event in events] == ["created", "updated", "status_changed"]


def test_goal_validation_rejects_status_in_generic_update(tmp_path):
    subject = make_subject(tmp_path)
    goal = workflow.create_goal(subject, "목표")
    with pytest.raises(ValueError, match="수정할 수 없는"):
        workflow.update_goal(subject, goal["id"], status="달성")
    with pytest.raises(ValueError, match="상태"):
        workflow.set_goal_status(subject, goal["id"], "자동판정")
    assert len(read_jsonl(subject / workflow.GOAL_HISTORY_FILE)) == 1


def test_service_plan_create_update_and_status_change(tmp_path):
    subject = make_subject(tmp_path)
    service = workflow.create_service_plan(
        subject,
        "도시락 지원",
        provider="따뜻한복지관",
        start_date="2026-08-01",
        end_date="2026-12-31",
        frequency="주 3회",
        manager="이사회복지사",
        status="진행 중",
        next_review_date="2026-09-30",
    )
    updated = workflow.update_service_plan(
        subject, service["id"], frequency="주 5회", response="만족함을 표현함"
    )
    stopped = workflow.set_service_plan_status(subject, service["id"], "중단", note="당사자 의사")

    assert updated["frequency"] == "주 5회"
    assert stopped["status"] == "중단"
    assert stopped["event_count"] == 3
    assert workflow.list_service_plans(subject, status="중단") == [stopped]


def test_service_plan_date_and_field_validation_leave_audit_unchanged(tmp_path):
    subject = make_subject(tmp_path)
    with pytest.raises(ValueError, match="시작일"):
        workflow.create_service_plan(subject, "잘못된 계획", start_date="2026-09-01", end_date="2026-08-01")
    assert not (subject / workflow.SERVICE_HISTORY_FILE).exists()

    service = workflow.create_service_plan(subject, "정상 계획", start_date="2026-08-01")
    with pytest.raises(ValueError, match="시작일"):
        workflow.update_service_plan(subject, service["id"], end_date="2026-07-31")
    with pytest.raises(ValueError, match="수정할 수 없는"):
        workflow.update_service_plan(subject, service["id"], status="완료")
    assert len(read_jsonl(subject / workflow.SERVICE_HISTORY_FILE)) == 1


def test_dashboard_summarizes_today_overdue_stale_and_statuses(tmp_path):
    active = make_subject(tmp_path, "001(오늘)", **{"대상자이름": "오늘사례", "중요표시": True})
    stale_subject = make_subject(
        tmp_path,
        "002(미기록)",
        **{"대상자이름": "미기록사례", "사례관리번호": "CASE-002", "사례상태": "점검"},
    )
    no_record = make_subject(
        tmp_path,
        "003(기록없음)",
        **{"대상자이름": "기록없음", "사례관리번호": "CASE-003", "사례상태": "접수"},
    )
    archived = make_subject(
        tmp_path,
        "004(종결)",
        **{"대상자이름": "종결사례", "사례관리번호": "CASE-004", "사례상태": "종결"},
    )
    workflow.add_consultation(
        active,
        consultation_record(**{"상담일시": "2026-08-20T10:00:00", "다음상담일": "2026-08-27"}),
    )
    workflow.add_consultation(
        stale_subject,
        consultation_record(**{"상담일시": "2026-07-20T10:00:00", "다음상담일": ""}),
    )
    workflow.create_action(active, "오늘 할 일", "2026-08-27")
    workflow.create_action(active, "지난 기한 일", "2026-08-26")
    workflow.create_action(active, "완료한 일", "2026-08-25")
    done = workflow.list_actions(active)[0]
    workflow.complete_action(active, done["id"])
    workflow.create_action(archived, "종결 사례의 지난 일", "2026-08-01")

    dashboard = workflow.build_dashboard(tmp_path, today=date(2026, 8, 27), stale_days=30)

    assert dashboard["counts"] == {
        "subjects": 4,
        "active_subjects": 3,
        "today": 2,  # 행동 1건 + 상담 예정 1건
        "overdue": 1,
        "stale": 2,
        "errors": 0,
    }
    assert dashboard["status_counts"]["진행"] == 1
    assert dashboard["status_counts"]["점검"] == 1
    assert dashboard["status_counts"]["접수"] == 1
    assert dashboard["status_counts"]["종결"] == 1
    assert {item["item_type"] for item in dashboard["today"]} == {"action", "consultation"}
    assert dashboard["overdue"][0]["action"]["title"] == "지난 기한 일"
    assert {item["reason"] for item in dashboard["stale"]} == {"stale", "no_record"}
    assert all(item["name"] != "종결사례" for item in dashboard["overdue"] + dashboard["stale"])


def test_dashboard_reports_one_broken_subject_without_hiding_healthy_ones(tmp_path):
    healthy = make_subject(tmp_path, "001(정상)", **{"대상자이름": "정상"})
    broken = make_subject(tmp_path, "002(손상)", **{"대상자이름": "손상"})
    (broken / workflow.CONSULTATION_FILE).write_text("not-json\n", encoding="utf-8")

    result = workflow.dashboard_summary(tmp_path, today="2026-08-27")

    assert [item["name"] for item in result["subjects"]] == ["정상"]
    assert result["counts"]["subjects"] == 1
    assert result["counts"]["errors"] == 1
    assert result["errors"][0]["subject_id"] == broken.name
    # 상태 파일은 읽었으므로 손상 사례도 상태 집계에는 반영된다.
    assert result["status_counts"]["진행"] == 2


def test_invalid_paths_and_json_are_rejected(tmp_path):
    outside = tmp_path / "not-a-subject"
    outside.mkdir()
    with pytest.raises(workflow.WorkflowError, match="올바른 대상자"):
        workflow.list_actions(outside)

    subject = make_subject(tmp_path, "001(손상)")
    (subject / workflow.INFO_FILE).write_text("[]", encoding="utf-8")
    with pytest.raises(workflow.WorkflowError, match="최상위"):
        workflow.load_subject_info(subject)


def test_validation_rejects_control_characters_and_bad_dates(tmp_path):
    subject = make_subject(tmp_path)
    with pytest.raises(ValueError, match="제어 문자"):
        workflow.create_action(subject, "안전하지 않음\x00")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        workflow.create_action(subject, "연락", "2026/08/27")
    with pytest.raises(ValueError, match="ISO"):
        workflow.add_consultation(subject, consultation_record(**{"상담일시": "어제"}))
    assert not (subject / workflow.ACTION_HISTORY_FILE).exists()
    assert not (subject / workflow.CONSULTATION_FILE).exists()
