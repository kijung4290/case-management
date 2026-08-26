"""외부 AI 전송 전에 직접 식별자를 토큰화하는 도구.

자유 서술 속 모든 개인정보를 완벽하게 발견하는 OCR/NER 도구는 아니다.
대상자정보.json의 ``비식별화추가치환``으로 가족명과 상세주소 등을 보완한다.
"""

from __future__ import annotations

import json
import re
import secrets
from typing import Any


FULL_DATE_PATTERNS = (
    re.compile(r"(?<!\d)(?:20\d{2}|\d{2})[./-](?:0?[1-9]|1[0-2])[./-](?:0?[1-9]|[12]\d|3[01])(?!\d)"),
    re.compile(r"(?<!\d)(?:20\d{2}|\d{2})\s*년\s*(?:0?[1-9]|1[0-2])\s*월\s*(?:0?[1-9]|[12]\d|3[01])\s*일"),
)
MONTH_PATTERNS = (
    re.compile(r"(?<!\d)(?:20\d{2}|\d{2})[./-](?:0?[1-9]|1[0-2])(?![./\d-])"),
    re.compile(r"(?<!\d)(?:20\d{2}|\d{2})\s*년\s*(?:0?[1-9]|1[0-2])\s*월"),
)


def _split_structured_line(line: str) -> tuple[str | None, list[str] | None]:
    if "\t" in line:
        return "tab", [cell.strip() for cell in line.split("\t")]
    stripped = line.strip()
    if stripped.startswith("|") and stripped.count("|") >= 2:
        return "pipe", [cell.strip() for cell in stripped.strip("|").split("|")]
    return None, None


class Redactor:
    """일반적인 직접 식별자를 가역 토큰 또는 비가역 마스킹 값으로 치환한다."""

    PHONE_RE = re.compile(
        r"(?<!\d)(?:(?:\+82|0082)[\s.-]?(?:\(0\)[\s.-]?)?0?\d{1,3}[\s).-]?\d{3,4}[\s.-]?\d{4}"
        r"|\(0\d{1,3}\)[\s.-]?\d{3,4}[\s.-]?\d{4}|0\d{1,3}[\s.-]?\d{3,4}[\s.-]?\d{4})(?!\d)"
    )
    EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
    RRN_RE = re.compile(r"(?<!\d)\d{6}\s*[- ]?\s*[1-8]\d{6}(?!\d)")
    ACCOUNT_NUMBER_RE = re.compile(r"(?<![\d+])\+?[0-9][0-9 .-]{7,}[0-9](?!\d)")
    ACCOUNT_LABEL_RE = re.compile(r"(?:계좌번호|은행계좌|계좌)")
    ADDRESS_LINE_RE = re.compile(r"(?im)^([ \t]*(?:주소|주소지|거주지)\s*[:|：]\s*)(.+)$")
    ADDRESS_TABLE_RE = re.compile(r"(?im)^(\s*\|\s*(?:주소|주소지|거주지)\s*\|\s*)([^|\n]+)(\s*\|.*)$")
    ADDRESS_JSON_RE = re.compile(r'(?im)^(\s*"(?:주소|주소지|거주지)"\s*:\s*")([^"]+)(".*)$')
    JSON_STRING_FIELD_RE = re.compile(
        r'(?P<prefix>"(?P<key>(?:\\.|[^"\\])*)"\s*:\s*")'
        r'(?P<value>(?:\\.|[^"\\])*)(?P<suffix>")'
    )
    JSON_NUMBER_FIELD_RE = re.compile(
        r'(?P<prefix>"(?P<key>(?:\\.|[^"\\])*)"\s*:\s*)'
        r'(?P<value>\+?[0-9][0-9 .-]{7,}[0-9])(?=\s*[,}\]])'
    )
    STRUCTURED_TOKEN_HEADERS = {
        "주소": "주소", "주소지": "주소", "거주지": "주소", "도로명주소": "주소", "상세주소": "주소",
        "대상자": "인물명", "대상자명": "인물명", "성명": "인물명", "이름": "인물명",
        "보호자": "인물명", "보호자명": "인물명", "가족성명": "인물명",
        "계좌": "계좌번호", "은행계좌": "계좌번호", "계좌번호": "계좌번호",
    }
    STRUCTURED_GENERIC_HEADER_NAMES = {
        "내용", "상담내용", "기록내용", "비고", "날짜", "일시", "상담일", "상담일자", "상담일시",
        "생년월일", "연령", "나이", "성별", "관계", "연락처", "전화번호", "서비스", "서비스명",
        "구분", "항목",
    }

    def __init__(self, case_config: dict[str, Any] | None = None) -> None:
        case_config = case_config or {}
        self.restore_map: dict[str, str] = {}
        self._counts: dict[str, int] = {}
        self._token_cache: dict[tuple[str, str], str] = {}
        self._nonce = "".join(secrets.choice("abcdef") for _ in range(24))
        self.fixed_values: list[tuple[str, str]] = []
        fixed_keys = {
            "대상자이름": "대상자명", "이름": "대상자명",
            "사례관리번호": "사례관리번호", "사례번호": "사례관리번호", "담당자": "담당자명",
        }
        for key, kind in fixed_keys.items():
            value = case_config.get(key)
            if isinstance(value, str) and value.strip() and "확인 필요" not in value:
                stripped = value.strip()
                if not self.RRN_RE.fullmatch(stripped):
                    self.fixed_values.append((stripped, self._token(kind, stripped)))

        user_map = case_config.get("비식별화추가치환", {})
        if user_map is None:
            user_map = {}
        if not isinstance(user_map, dict):
            raise ValueError("비식별화추가치환은 {원문: 이름표} 형식의 객체여야 합니다.")
        for raw, label in user_map.items():
            if not isinstance(raw, str) or not raw.strip() or not isinstance(label, str) or not label.strip():
                raise ValueError("비식별화추가치환의 원문과 이름표는 비어 있지 않은 문자열이어야 합니다.")
            original = raw.strip()
            if self.RRN_RE.fullmatch(original):
                continue
            safe_label = re.sub(r"[^0-9A-Za-z가-힣_-]+", "_", label).strip("_") or "추가정보"
            replacement = (
                "[계좌번호 비공개]"
                if self._structured_field_kind(safe_label) == "계좌번호" or self._is_likely_account_number(original)
                else self._token(safe_label, original)
            )
            self.fixed_values.append((original, replacement))
        self.fixed_values.sort(key=lambda item: len(item[0]), reverse=True)

    def _token(self, kind: str, original: str) -> str:
        safe_kind = re.sub(r"[^0-9A-Za-z가-힣_-]+", "_", kind).strip("_") or "정보"
        safe_kind = safe_kind.translate(str.maketrans("0123456789", "abcdefghij"))
        key = (safe_kind, original)
        if key in self._token_cache:
            return self._token_cache[key]
        self._counts[safe_kind] = self._counts.get(safe_kind, 0) + 1
        token = f"⟦CFM_{self._nonce}_{safe_kind}_{self._counts[safe_kind]:03d}⟧"
        self._token_cache[key] = token
        self.restore_map[token] = original
        return token

    @classmethod
    def _structured_field_kind(cls, raw_header: str) -> str | None:
        normalized = re.sub(r"[\s_./()-]+", "", raw_header).lower()
        if normalized in cls.STRUCTURED_TOKEN_HEADERS:
            return cls.STRUCTURED_TOKEN_HEADERS[normalized]
        if normalized.endswith("주소") or normalized in {"주소지", "거주지", "실거주지"}:
            return "주소"
        if normalized.endswith("계좌번호") or normalized in {"입금계좌", "출금계좌", "급여계좌", "후원금계좌"}:
            return "계좌번호"
        if normalized in {"대상자성명", "보호자성명", "가족이름", "세대주", "세대주명", "클라이언트명", "clientname", "ct명"}:
            return "인물명"
        return None

    @staticmethod
    def _is_redaction_token(value: str) -> bool:
        return bool(re.fullmatch(r"⟦CFM_[a-f]+_.+_\d{3}⟧", value))

    @classmethod
    def _is_likely_account_number(cls, candidate: str) -> bool:
        value = candidate.strip()
        if not cls.ACCOUNT_NUMBER_RE.fullmatch(value) or cls.PHONE_RE.fullmatch(value) or cls.RRN_RE.fullmatch(value):
            return False
        if any(pattern.fullmatch(value) for pattern in (*FULL_DATE_PATTERNS, *MONTH_PATTERNS)):
            return False
        return len(re.sub(r"\D", "", value)) >= 9

    @classmethod
    def _mask_labeled_accounts(cls, text: str) -> str:
        def replace(match: re.Match[str]) -> str:
            return "[계좌번호 비공개]" if cls._is_likely_account_number(match.group(0)) else match.group(0)

        return "".join(
            cls.ACCOUNT_NUMBER_RE.sub(replace, line) if cls.ACCOUNT_LABEL_RE.search(line) else line
            for line in text.splitlines(keepends=True)
        )

    @classmethod
    def has_unmasked_labeled_account(cls, text: str) -> bool:
        return cls._mask_labeled_accounts(text) != text

    def _redact_json_fields(self, text: str) -> str:
        def string_value(match: re.Match[str]) -> str:
            try:
                key = json.loads(f'"{match.group("key")}"')
            except (json.JSONDecodeError, TypeError):
                key = match.group("key")
            kind = self._structured_field_kind(str(key))
            value = match.group("value")
            if not kind or not value or self._is_redaction_token(value):
                return match.group(0)
            replacement = "[계좌번호 비공개]" if kind == "계좌번호" else self._token(kind, value)
            return match.group("prefix") + replacement + match.group("suffix")

        def number_value(match: re.Match[str]) -> str:
            try:
                key = json.loads(f'"{match.group("key")}"')
            except (json.JSONDecodeError, TypeError):
                key = match.group("key")
            if self._structured_field_kind(str(key)) != "계좌번호":
                return match.group(0)
            return match.group("prefix") + '"[계좌번호 비공개]"'

        return self.JSON_NUMBER_FIELD_RE.sub(number_value, self.JSON_STRING_FIELD_RE.sub(string_value, text))

    def _redact_structured_fields(self, text: str) -> str:
        active_kind: str | None = None
        token_columns: dict[int, str] = {}
        output: list[str] = []
        for line in text.splitlines():
            if not line.strip():
                active_kind, token_columns = None, {}
                output.append(line)
                continue
            kind, cells = _split_structured_line(line)
            if kind and cells is not None:
                normalized = [re.sub(r"[\s_./()-]+", "", cell).lower() for cell in cells]
                if len(cells) == 2:
                    field_kind = self._structured_field_kind(normalized[0])
                    value = cells[1].strip()
                    if field_kind and value and normalized[1] not in self.STRUCTURED_GENERIC_HEADER_NAMES and not self._is_redaction_token(value):
                        cells[1] = "[계좌번호 비공개]" if field_kind == "계좌번호" else self._token(field_kind, value)
                        output.append("\t".join(cells) if kind == "tab" else "| " + " | ".join(cells) + " |")
                        active_kind, token_columns = None, {}
                        continue
                found = {i: field_kind for i, value in enumerate(normalized) if (field_kind := self._structured_field_kind(value))}
                if found:
                    active_kind, token_columns = kind, found
                    output.append(line)
                    continue
                if kind == active_kind and token_columns:
                    for index, token_kind in token_columns.items():
                        if index < len(cells) and cells[index].strip() and not self._is_redaction_token(cells[index].strip()):
                            cells[index] = "[계좌번호 비공개]" if token_kind == "계좌번호" else self._token(token_kind, cells[index].strip())
                    output.append("\t".join(cells) if kind == "tab" else "| " + " | ".join(cells) + " |")
                    continue
            active_kind, token_columns = None, {}
            output.append(line)
        return "\n".join(output)

    def redact(self, text: str) -> str:
        for original, token in self.fixed_values:
            text = text.replace(original, token)
        text = self.RRN_RE.sub("[주민등록번호 비공개]", text)
        text = self._redact_json_fields(text)
        text = self._mask_labeled_accounts(text)
        text = self._redact_structured_fields(text)

        def address(match: re.Match[str]) -> str:
            suffix = match.group(3) if match.lastindex and match.lastindex >= 3 else ""
            value = match.group(2).strip()
            return match.group(0) if self._is_redaction_token(value) else match.group(1) + self._token("주소", value) + suffix

        text = self.ADDRESS_TABLE_RE.sub(address, text)
        text = self.ADDRESS_JSON_RE.sub(address, text)
        text = self.ADDRESS_LINE_RE.sub(address, text)
        text = self.EMAIL_RE.sub(lambda match: self._token("이메일", match.group(0)), text)
        text = self.PHONE_RE.sub(lambda match: self._token("전화번호", match.group(0)), text)
        return self._mask_labeled_accounts(text)

    def restore(self, text: str) -> str:
        ordered = sorted(self.restore_map.items(), key=lambda item: len(item[0]), reverse=True)
        for _ in range(len(ordered) + 1):
            previous = text
            for token, original in ordered:
                text = text.replace(token, original)
            if text == previous:
                break
        text = self.RRN_RE.sub("[주민등록번호 비공개]", text)
        return self._mask_labeled_accounts(text)

