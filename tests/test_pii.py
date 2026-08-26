from scripts.pii import Redactor


def test_redactor_round_trip_and_permanent_masks():
    redactor = Redactor(
        {
            "대상자이름": "홍길동",
            "사례관리번호": "2026-001",
            "담당자": "김복지",
            "비식별화추가치환": {"홍길순": "가족1"},
        }
    )
    source = (
        "대상자 홍길동, 가족 홍길순, 담당자 김복지\n"
        "전화: 010-1234-5678 / 이메일: person@example.com\n"
        "주소: 강원특별자치도 원주시 무실동 1\n"
        "주민번호 900101-1234567\n계좌번호: 123-456-789012"
    )

    redacted = redactor.redact(source)

    assert "홍길동" not in redacted
    assert "홍길순" not in redacted
    assert "010-1234-5678" not in redacted
    assert "person@example.com" not in redacted
    assert "900101-1234567" not in redacted
    assert "123-456-789012" not in redacted
    assert "[주민등록번호 비공개]" in redacted
    assert "[계좌번호 비공개]" in redacted

    restored = redactor.restore(redacted)
    assert "홍길동" in restored
    assert "홍길순" in restored
    assert "010-1234-5678" in restored
    assert "person@example.com" in restored
    assert "900101-1234567" not in restored
    assert "123-456-789012" not in restored


def test_redactor_handles_structured_table_and_json():
    redactor = Redactor({})
    source = '| 성명 | 주소 | 계좌번호 |\n| 박민수 | 원주시 중앙동 1 | 12345678901 |\n{"보호자명":"최보호","주소":"원주시 단구동"}'
    redacted = redactor.redact(source)
    assert "박민수" not in redacted
    assert "최보호" not in redacted
    assert "원주시" not in redacted
    assert "12345678901" not in redacted


def test_invalid_custom_replacement_is_rejected():
    try:
        Redactor({"비식별화추가치환": ["잘못된 형식"]})
    except ValueError as exc:
        assert "비식별화추가치환" in str(exc)
    else:
        raise AssertionError("잘못된 치환표를 거부해야 합니다.")

