"""소리노트 내보내기에서 발언을 골라 읽고, 저장된 업무의 기간별 변화를 계산한다."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, timedelta

from scripts import llm_client

MAX_BYTES = 2 * 1024 * 1024
STAMP = re.compile(r"^\[((?:\d{2,}:)?[0-5]\d:[0-5]\d)\]\s*(.*)$")
CUE = re.compile(r"^(\d{2,}:[0-5]\d:[0-5]\d)[,.]\d{3}\s*-->\s*\d{2,}:[0-5]\d:[0-5]\d[,.]\d{3}.*$")
SPEAKER = re.compile(r"^([^:：\n]{1,32})[:：]\s+(.+)$")


@dataclass(frozen=True)
class Speech:
    stamp: str
    speaker: str
    text: str

    def quote(self) -> str:
        who = f"{self.speaker}: " if self.speaker else ""
        when = f"[{self.stamp}] " if self.stamp else ""
        return f"{when}{who}{self.text}"


def parse_transcript(data: bytes) -> list[Speech]:
    if len(data) > MAX_BYTES:
        raise ValueError("2MB 이하의 전사문을 선택해 주세요.")
    try:
        text = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError as exc:
        raise ValueError("UTF-8로 저장한 TXT, MD, SRT 파일을 사용하세요.") from exc
    if "\x00" in text:
        raise ValueError("텍스트 파일만 읽을 수 있습니다.")
    # 제목·메모·책갈피·핵심 구간을 원문 인용에 섞지 않는다.
    sections = re.split(r"(?m)^(?:##[ \t]+)?전사문[ \t]*$", text)
    source = sections[-1].strip()
    rows: list[tuple[str, str]] = []
    lines = [line.strip() for line in source.splitlines()]
    if any(CUE.fullmatch(line) for line in lines):
        for block in re.split(r"\n\s*\n", source):
            parts = [line.strip() for line in block.splitlines()]
            if parts and parts[0].isdigit():
                parts = parts[1:]
            cue = CUE.fullmatch(parts[0]) if parts else None
            if not cue or len(parts) < 2:
                raise ValueError("SRT 자막의 시간과 빈 줄을 확인하세요.")
            rows.append((cue[1], " ".join(parts[1:])))
    elif any(STAMP.match(line) for line in lines):
        for line in lines:
            m = STAMP.match(line)
            if m:
                rows.append((m[1], m[2]))
            elif line and rows:
                rows[-1] = (rows[-1][0], rows[-1][1] + " " + line)
    elif "-->" in source or len(sections) > 1:
        raise ValueError("전사문에 올바른 시각과 발언이 없습니다.")
    else:
        rows = [("", line) for line in lines if line]
    speeches = []
    for when, raw in rows:
        if not raw.strip():
            continue
        match = SPEAKER.match(raw)
        speeches.append(Speech(when, match[1].strip() if match else "", match[2] if match else raw))
    if not speeches:
        raise ValueError("읽을 수 있는 발언이 없습니다.")
    return speeches


def suggest_quotes(speeches: list[Speech], provider: llm_client.Provider) -> list[int]:
    """AI가 만든 문장은 가져오지 않고, 실제 후보에 해당하는 번호만 사용한다."""
    if not speeches or len(speeches) > 100:
        raise ValueError("발언을 1~100개로 좁혀 주세요.")
    schema = {
        "type": "object", "properties": {"pick": {"type": "array", "items": {"type": "integer"},
                                                "maxItems": 5}},
        "required": ["pick"], "additionalProperties": False,
    }
    payload = "\n".join(f"{i}. {item.text}" for i, item in enumerate(speeches, 1))
    response = llm_client.local_text(
        provider, payload,
        "상담 발언 중 당사자의 욕구, 달라진 점, 구체적인 요청이나 합의가 드러나는 발언만 최대 5개 고르세요. "
        '인사와 추임새는 제외합니다. 1부터 시작하는 원문 번호만 {"pick":[1,3]} 형식으로 반환하세요.',
        schema=schema,
    )
    try:
        picks = json.loads(response)["pick"]
        if not isinstance(picks, list):
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("추천 결과를 읽지 못했습니다. 직접 선택해 주세요.") from exc
    return sorted({n - 1 for n in picks if type(n) is int and 1 <= n <= len(speeches)})[:5]


def activity(consultations: list[dict], actions: list[dict], end: date, days: int) -> dict:
    """선택 기간과 직전 같은 일수의 기록 건수를 비교한다. 건강·위험도 점수는 산출하지 않는다."""
    if days not in (30, 90, 180, 365):
        raise ValueError("지원하지 않는 기간입니다.")
    start = end - timedelta(days=days - 1)
    previous = start - timedelta(days=days)
    step = 7 if days <= 90 else 30
    fields = ("상담", "서비스 기록", "행동 완료")
    current = dict.fromkeys(fields, 0)
    prior = current.copy()
    groups = []
    for offset in range(0, days, step):
        a = start + timedelta(days=offset)
        b = min(a + timedelta(days=step - 1), end)
        groups.append({"기간": f"{a:%m/%d}~{b:%m/%d}", **current})

    def count(value: str, field: str) -> None:
        if not value:
            return
        day = date.fromisoformat(value[:10])
        if start <= day <= end:
            current[field] += 1
            groups[(day - start).days // step][field] += 1
        elif previous <= day < start:
            prior[field] += 1

    for record in consultations:
        count(record["상담일시"], "상담")
        if record.get("제공서비스"):
            count(record["상담일시"], "서비스 기록")
    for action in actions:
        if action.get("status") == "completed":
            count(action.get("completed_at", ""), "행동 완료")
    return {"start": start, "end": end, "previous": previous, "current": current,
            "prior": prior, "groups": groups}


COMPARISON_FIELDS = ("당사자발언", "확인사실", "담당자관찰", "제공서비스", "합의내용", "다음행동", "기한", "다음상담일")


def comparison_text(before: dict, after: dict) -> str:
    parts = ["상담 변화 비교", "기록일은 상담일 기준입니다. 공란은 미기록을 뜻합니다."]
    for label, record in (("이전", before), ("이후", after)):
        parts.append(f"\n{label} 상담 · {record['상담일시']} · {record['방식']}")
        for field in COMPARISON_FIELDS:
            value = record.get(field)
            if isinstance(value, list):
                value = ", ".join(value)
            parts.append(f"{field} | {value or '미기록'}")
    return "\n".join(parts)
