"""사례관리 담당자의 일상 업무 기록을 로컬에 안전하게 저장한다.

상담기록과 업무 이력은 JSONL 이벤트로 추가만 하며, 대상자나 업무를
물리적으로 삭제하는 API는 제공하지 않는다. 현재 상태가 필요한 자료는 이벤트를
오래된 순서로 적용해 계산한다.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any


INFO_FILE = "대상자정보.json"
SUBJECT_INFO_HISTORY_FILE = "대상자정보변경이력.jsonl"
CONSULTATION_FILE = "상담기록.jsonl"
ACTION_HISTORY_FILE = "다음행동이력.jsonl"
GOAL_HISTORY_FILE = "목표이력.jsonl"
SERVICE_HISTORY_FILE = "서비스계획이력.jsonl"

SUBJECT_STATUSES = ("접수", "진행", "점검", "종결 검토", "종결", "보관")
INACTIVE_SUBJECT_STATUSES = frozenset({"종결", "보관"})
CONSULTATION_METHODS = ("방문", "내방", "전화", "온라인", "기관협의", "기타")
GOAL_STATUSES = ("계획", "진행 중", "보류", "달성", "중단", "종결")
SERVICE_STATUSES = ("계획", "진행 중", "일시중지", "완료", "중단")

CONSULTATION_FIELDS = (
    "상담일시",
    "방식",
    "장소",
    "참석자",
    "당사자발언",
    "확인사실",
    "담당자관찰",
    "제공서비스",
    "합의내용",
    "다음행동",
    "기한",
    "다음상담일",
)
CONSULTATION_ALIASES = {
    "consulted_at": "상담일시",
    "method": "방식",
    "place": "장소",
    "attendees": "참석자",
    "client_statement": "당사자발언",
    "confirmed_facts": "확인사실",
    "worker_observation": "담당자관찰",
    "services_provided": "제공서비스",
    "agreement": "합의내용",
    "next_action": "다음행동",
    "due_date": "기한",
    "next_consultation_date": "다음상담일",
}

_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,80}$")
_INVALID_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_UNSET = object()
_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


class WorkflowError(RuntimeError):
    """업무관리 자료를 읽거나 저장할 수 없을 때 발생한다."""


def _lock_for(path: Path) -> threading.RLock:
    key = os.path.normcase(str(path.resolve()))
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _clean_text(value: Any, field: str, *, required: bool = False, max_length: int = 20_000) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{field}은(는) 문자열이어야 합니다.")
    cleaned = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if _INVALID_CONTROL.search(cleaned):
        raise ValueError(f"{field}에 저장할 수 없는 제어 문자가 있습니다.")
    if required and not cleaned:
        raise ValueError(f"{field}을(를) 입력해 주세요.")
    if len(cleaned) > max_length:
        raise ValueError(f"{field}은(는) {max_length:,}자 이하로 입력해 주세요.")
    return cleaned


def _clean_string_list(value: Any, field: str) -> list[str]:
    if value is None or value == "":
        return []
    values: Sequence[Any] = [value] if isinstance(value, str) else value
    if isinstance(values, (bytes, bytearray)) or not isinstance(values, Sequence):
        raise ValueError(f"{field}은(는) 문자열 또는 문자열 목록이어야 합니다.")
    result: list[str] = []
    for item in values:
        cleaned = _clean_text(item, field, required=True, max_length=300)
        if cleaned not in result:
            result.append(cleaned)
    if len(result) > 100:
        raise ValueError(f"{field}은(는) 100개 이하로 입력해 주세요.")
    return result


def _normalize_date(value: Any, field: str, *, required: bool = False) -> str:
    if value is None or value == "":
        if required:
            raise ValueError(f"{field}을(를) 입력해 주세요.")
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = _clean_text(value, field, required=True, max_length=10)
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as exc:
        raise ValueError(f"{field}은(는) YYYY-MM-DD 형식으로 입력해 주세요.") from exc


def _normalize_datetime(value: Any, field: str, *, required: bool = False) -> str:
    if value is None or value == "":
        if required:
            raise ValueError(f"{field}을(를) 입력해 주세요.")
        return ""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime.combine(value, time.min)
    else:
        text = _clean_text(value, field, required=True, max_length=40)
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"{field}은(는) ISO 날짜·시간 형식으로 입력해 주세요.") from exc
    return parsed.isoformat(timespec="seconds")


def _validated_id(value: Any, label: str) -> str:
    identifier = _clean_text(value, label, required=True, max_length=80)
    if not _ID_PATTERN.fullmatch(identifier):
        raise ValueError(f"올바른 {label}가 아닙니다.")
    return identifier


def _validate_subject_dir(subject_dir: str | Path) -> Path:
    supplied = Path(subject_dir)
    if supplied.is_symlink():
        raise WorkflowError("심볼릭 대상자 폴더는 사용할 수 없습니다.")
    folder = supplied.resolve()
    info_path = folder / INFO_FILE
    if not folder.is_dir() or not info_path.is_file() or info_path.is_symlink():
        raise WorkflowError("올바른 대상자 폴더가 아닙니다.")
    return folder


def _managed_path(folder: Path, filename: str) -> Path:
    path = (folder / filename).resolve()
    if path.parent != folder or path.name != filename:
        raise WorkflowError("안전하지 않은 저장 경로입니다.")
    if path.exists() and path.is_symlink():
        raise WorkflowError("심볼릭 업무관리 파일은 사용할 수 없습니다.")
    return path


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    except Exception:
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise


def _read_json(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WorkflowError(f"{label}을(를) 읽을 수 없습니다.") from exc
    if not isinstance(value, dict):
        raise WorkflowError(f"{label}의 최상위 값은 객체여야 합니다.")
    return value


def _read_jsonl(path: Path, label: str) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    if path.is_symlink():
        raise WorkflowError(f"심볼릭 {label} 파일은 사용할 수 없습니다.")
    records: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError as exc:
        raise WorkflowError(f"{label}을(를) 읽을 수 없습니다.") from exc
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise WorkflowError(f"{label} {number}번째 줄이 손상되었습니다.") from exc
        if not isinstance(value, dict):
            raise WorkflowError(f"{label} {number}번째 줄은 객체여야 합니다.")
        records.append(value)
    return records


def _atomic_append_jsonl(path: Path, value: Mapping[str, Any], label: str) -> None:
    """기존 내용+새 이벤트를 임시 파일에 쓴 뒤 한 번에 교체한다."""
    with _lock_for(path):
        # 손상된 이력 뒤에 새 기록을 붙여 문제를 숨기지 않는다.
        _read_jsonl(path, label)
        try:
            content = path.read_text(encoding="utf-8") if path.exists() else ""
        except OSError as exc:
            raise WorkflowError(f"{label}을(를) 읽을 수 없습니다.") from exc
        # 감사로그의 기존 바이트를 바꾸지 않고 끝에만 새 행을 붙인다.
        if content and not content.endswith(("\n", "\r")):
            content += "\n"
        content += json.dumps(dict(value), ensure_ascii=False) + "\n"
        try:
            _atomic_write_text(path, content)
        except (OSError, TypeError, ValueError) as exc:
            raise WorkflowError(f"{label}을(를) 저장할 수 없습니다.") from exc


def load_subject_info(subject_dir: str | Path) -> dict[str, Any]:
    folder = _validate_subject_dir(subject_dir)
    return _read_json(_managed_path(folder, INFO_FILE), INFO_FILE)


def list_subjects(root: str | Path, *, include_archived: bool = False) -> list[Path]:
    """루트 바로 아래의 유효한 대상자 폴더만 반환한다."""
    supplied = Path(root)
    if supplied.is_symlink():
        raise WorkflowError("심볼릭 대상자 루트는 사용할 수 없습니다.")
    root_path = supplied.resolve()
    if not root_path.exists():
        return []
    if not root_path.is_dir():
        raise WorkflowError("대상자 루트는 폴더여야 합니다.")
    subjects: list[Path] = []
    for item in root_path.iterdir():
        if item.is_symlink() or not item.is_dir() or item.name.startswith("000("):
            continue
        info_path = item / INFO_FILE
        if not info_path.is_file() or info_path.is_symlink():
            continue
        if not include_archived:
            info = _read_json(info_path, INFO_FILE)
            if str(info.get("사례상태", "진행")) in INACTIVE_SUBJECT_STATUSES:
                continue
        subjects.append(item.resolve())
    return sorted(subjects, key=lambda value: value.name.casefold())


def _save_subject_info(folder: Path, info: Mapping[str, Any], changes: Mapping[str, Any]) -> None:
    info_path = _managed_path(folder, INFO_FILE)
    history_path = _managed_path(folder, SUBJECT_INFO_HISTORY_FILE)
    try:
        with _lock_for(info_path):
            _atomic_write_text(info_path, json.dumps(dict(info), ensure_ascii=False, indent=2) + "\n")
        _atomic_append_jsonl(
            history_path,
            {
                "event_id": uuid.uuid4().hex,
                "timestamp": str(info["수정시각"]),
                "event_type": "updated",
                "changes": dict(changes),
            },
            "대상자정보 변경이력",
        )
    except (OSError, TypeError, ValueError) as exc:
        if isinstance(exc, WorkflowError):
            raise
        raise WorkflowError("대상자 정보를 저장할 수 없습니다.") from exc


def update_subject_info(
    subject_dir: str | Path,
    *,
    name: Any = _UNSET,
    case_number: Any = _UNSET,
    manager: Any = _UNSET,
    status: Any = _UNSET,
    important: Any = _UNSET,
) -> dict[str, Any]:
    """허용된 대상자 정보만 수정하고 변경 이력을 남긴다."""
    folder = _validate_subject_dir(subject_dir)
    info = load_subject_info(folder)
    updates: dict[str, Any] = {}
    if name is not _UNSET:
        updates["대상자이름"] = _clean_text(name, "대상자 이름", required=True, max_length=120)
    if case_number is not _UNSET:
        updates["사례관리번호"] = _clean_text(case_number, "사례관리번호", required=True, max_length=120)
    if manager is not _UNSET:
        updates["담당자"] = _clean_text(manager, "담당자", max_length=120)
    if status is not _UNSET:
        clean_status = _clean_text(status, "사례 상태", required=True, max_length=20)
        if clean_status not in SUBJECT_STATUSES:
            raise ValueError("사례 상태가 올바르지 않습니다.")
        updates["사례상태"] = clean_status
    if important is not _UNSET:
        if not isinstance(important, bool):
            raise ValueError("중요 표시는 참/거짓 값이어야 합니다.")
        updates["중요표시"] = important
    if not updates:
        raise ValueError("수정할 대상자 정보가 없습니다.")

    timestamp = _now_iso()
    changes = {
        key: {"before": info.get(key), "after": value}
        for key, value in updates.items()
        if info.get(key) != value
    }
    if not changes:
        return info
    info.update(updates)
    info["수정시각"] = timestamp
    _save_subject_info(folder, info, changes)
    return info


def archive_subject(
    subject_dir: str | Path,
    *,
    status: str = "보관",
    reason: str = "",
) -> dict[str, Any]:
    """폴더를 삭제하지 않고 종결 또는 보관 상태로 전환한다."""
    if status not in INACTIVE_SUBJECT_STATUSES:
        raise ValueError("보관 처리 상태는 '종결' 또는 '보관'이어야 합니다.")
    folder = _validate_subject_dir(subject_dir)
    info = load_subject_info(folder)
    timestamp = _now_iso()
    clean_reason = _clean_text(reason, "종결·보관 사유", max_length=2_000)
    updates = {
        "사례상태": status,
        "종결보관시각": timestamp,
        "종결보관사유": clean_reason,
    }
    changes = {
        key: {"before": info.get(key), "after": value}
        for key, value in updates.items()
        if info.get(key) != value
    }
    info.update(updates)
    info["수정시각"] = timestamp
    _save_subject_info(folder, info, changes)
    return info


def _normalize_consultation(record: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(record, Mapping):
        raise ValueError("상담기록은 항목별 객체로 입력해 주세요.")
    normalized_input: dict[str, Any] = {}
    allowed = set(CONSULTATION_FIELDS) | set(CONSULTATION_ALIASES)
    unknown = set(record) - allowed
    if unknown:
        raise ValueError("지원하지 않는 상담기록 항목입니다: " + ", ".join(sorted(map(str, unknown))))
    for key, value in record.items():
        canonical = CONSULTATION_ALIASES.get(str(key), str(key))
        if canonical in normalized_input:
            raise ValueError(f"{canonical} 항목이 중복되었습니다.")
        normalized_input[canonical] = value

    result: dict[str, Any] = {}
    result["상담일시"] = _normalize_datetime(
        normalized_input.get("상담일시"), "상담일시", required=True
    )
    method = _clean_text(normalized_input.get("방식"), "상담 방식", required=True, max_length=20)
    if method not in CONSULTATION_METHODS:
        raise ValueError("상담 방식이 올바르지 않습니다.")
    result["방식"] = method
    result["장소"] = _clean_text(normalized_input.get("장소"), "장소", max_length=500)
    result["참석자"] = _clean_string_list(normalized_input.get("참석자"), "참석자")
    for field in ("당사자발언", "확인사실", "담당자관찰", "합의내용", "다음행동"):
        result[field] = _clean_text(normalized_input.get(field), field)
    result["제공서비스"] = _clean_string_list(
        normalized_input.get("제공서비스"), "제공서비스"
    )
    result["기한"] = _normalize_date(normalized_input.get("기한"), "다음 행동 기한")
    result["다음상담일"] = _normalize_date(
        normalized_input.get("다음상담일"), "다음 상담일"
    )
    if result["기한"] and not result["다음행동"]:
        raise ValueError("기한을 입력했다면 다음 행동도 입력해 주세요.")
    return result


def add_consultation(subject_dir: str | Path, record: Mapping[str, Any]) -> dict[str, Any]:
    """구조화된 상담기록 하나를 수정 불가능한 새 행으로 추가한다."""
    folder = _validate_subject_dir(subject_dir)
    value = {
        "id": uuid.uuid4().hex,
        "created_at": _now_iso(),
        **_normalize_consultation(record),
    }
    _atomic_append_jsonl(
        _managed_path(folder, CONSULTATION_FILE), value, "상담기록"
    )
    return value


def list_consultations(
    subject_dir: str | Path,
    *,
    limit: int | None = None,
    newest_first: bool = False,
) -> list[dict[str, Any]]:
    folder = _validate_subject_dir(subject_dir)
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0):
        raise ValueError("조회 개수는 1 이상의 정수여야 합니다.")
    records = _read_jsonl(_managed_path(folder, CONSULTATION_FILE), "상담기록")
    if newest_first:
        records.reverse()
        # 원본 순서는 유지하되 최신 조회는 뒤늦게 입력한 과거 상담도 일시순으로 정렬한다.
        try:
            records.sort(
                key=lambda r: datetime.fromisoformat(r["상담일시"]).timestamp(), reverse=True
            )
        except (TypeError, ValueError, KeyError, OSError, OverflowError) as exc:
            raise WorkflowError("저장된 상담일시를 확인해 주세요.") from exc
    return records[:limit] if limit is not None else records


def save_consultation_and_action(subject_dir: str | Path, record: Mapping[str, Any]) -> dict[str, Any]:
    """같은 기록을 재시도하면 이미 저장한 행은 그대로 두고 누락된 행동만 연결한다."""
    folder = _validate_subject_dir(subject_dir)
    clean = _normalize_consultation(record)
    title = _clean_text(clean["다음행동"], "다음 행동", max_length=500)
    if not any(clean[k] for k in ("당사자발언", "확인사실", "담당자관찰", "제공서비스", "합의내용", "다음행동")):
        raise ValueError("상담 내용이나 다음 행동을 한 가지 이상 입력해 주세요.")
    with _lock_for(_managed_path(folder, CONSULTATION_FILE)):
        actions = list_actions(folder) if title else []
        existing = next((item for item in list_consultations(folder)
                         if all(item.get(k) == v for k, v in clean.items())), None)
        if existing and (not title or any(a.get("source_consultation_id") == existing["id"] for a in actions)):
            raise ValueError("같은 상담기록이 이미 저장되어 있습니다. 상담 흐름에서 확인하세요.")
        saved = existing or add_consultation(folder, clean)
        if title:
            try:
                create_action(folder, title, clean["기한"], source_consultation_id=saved["id"])
            except (ValueError, WorkflowError) as exc:
                raise WorkflowError("상담은 저장됐지만 행동 등록에 실패했습니다. 내용을 바꾸지 않고 다시 저장하면 행동만 등록합니다.") from exc
        return saved


def _new_event(entity_id: str, event_type: str, data: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "event_id": uuid.uuid4().hex,
        "timestamp": _now_iso(),
        "entity_id": entity_id,
        "event_type": event_type,
        "data": dict(data),
    }


def _reduce_entities(events: list[dict[str, Any]], label: str) -> dict[str, dict[str, Any]]:
    entities: dict[str, dict[str, Any]] = {}
    for index, event in enumerate(events, start=1):
        try:
            entity_id = _validated_id(event["entity_id"], f"{label} ID")
            event_type = str(event["event_type"])
            timestamp = str(event["timestamp"])
            data = event["data"]
        except (KeyError, TypeError, ValueError) as exc:
            raise WorkflowError(f"{label} 이력 {index}번째 이벤트가 올바르지 않습니다.") from exc
        if not isinstance(data, dict):
            raise WorkflowError(f"{label} 이력 {index}번째 데이터가 올바르지 않습니다.")
        if event_type == "created":
            if entity_id in entities:
                raise WorkflowError(f"{label} 이력에 중복 생성 이벤트가 있습니다.")
            entities[entity_id] = {
                "id": entity_id,
                **data,
                "created_at": timestamp,
                "updated_at": timestamp,
                "event_count": 1,
            }
            continue
        if entity_id not in entities:
            raise WorkflowError(f"{label} 이력이 생성 이벥트보다 먼저 나타납니다.")
        entity = entities[entity_id]
        if event_type == "updated":
            entity.update(data)
        elif event_type == "status_changed":
            entity["status"] = data.get("status")
            entity["status_note"] = data.get("note", "")
        else:
            raise WorkflowError(f"지원하지 않는 {label} 이벤트입니다: {event_type}")
        entity["updated_at"] = timestamp
        entity["event_count"] += 1
    return entities


def _action_states(folder: Path) -> dict[str, dict[str, Any]]:
    events = _read_jsonl(_managed_path(folder, ACTION_HISTORY_FILE), "다음 행동 이력")
    actions: dict[str, dict[str, Any]] = {}
    for index, event in enumerate(events, start=1):
        try:
            action_id = _validated_id(event["action_id"], "다음 행동 ID")
            event_type = str(event["event_type"])
            timestamp = str(event["timestamp"])
            data = event["data"]
        except (KeyError, TypeError, ValueError) as exc:
            raise WorkflowError(f"다음 행동 이력 {index}번째 이벤트가 올바르지 않습니다.") from exc
        if not isinstance(data, dict):
            raise WorkflowError(f"다음 행동 이력 {index}번째 데이터가 올바르지 않습니다.")
        if event_type == "created":
            if action_id in actions:
                raise WorkflowError("다음 행동 이력에 중복 생성 이벤트가 있습니다.")
            actions[action_id] = {
                "id": action_id,
                **data,
                "status": "pending",
                "created_at": timestamp,
                "updated_at": timestamp,
                "completed_at": "",
                "postponements": [],
                "event_count": 1,
            }
        elif action_id not in actions:
            raise WorkflowError("다음 행동 이력이 생성 이벤트보다 먼저 나타납니다.")
        elif event_type == "completed":
            actions[action_id]["status"] = "completed"
            actions[action_id]["completed_at"] = data.get("completed_at", timestamp)
            actions[action_id]["completion_note"] = data.get("note", "")
            actions[action_id]["updated_at"] = timestamp
            actions[action_id]["event_count"] += 1
        elif event_type == "postponed":
            action = actions[action_id]
            action["postponements"].append(
                {
                    "from": data.get("previous_due_date", ""),
                    "to": data.get("new_due_date", ""),
                    "reason": data.get("reason", ""),
                    "timestamp": timestamp,
                }
            )
            action["due_date"] = data.get("new_due_date", "")
            action["updated_at"] = timestamp
            action["event_count"] += 1
        else:
            raise WorkflowError(f"지원하지 않는 다음 행동 이벤트입니다: {event_type}")
    return actions


def create_action(
    subject_dir: str | Path,
    title: str,
    due_date: date | str | None = None,
    *,
    assignee: str = "",
    notes: str = "",
    source_consultation_id: str = "",
) -> dict[str, Any]:
    folder = _validate_subject_dir(subject_dir)
    source_id = ""
    if source_consultation_id:
        source_id = _validated_id(source_consultation_id, "상담기록 ID")
        if not any(item.get("id") == source_id for item in list_consultations(folder)):
            raise ValueError("연결할 상담기록을 찾을 수 없습니다.")
    action_id = uuid.uuid4().hex
    event = {
        "event_id": uuid.uuid4().hex,
        "timestamp": _now_iso(),
        "action_id": action_id,
        "event_type": "created",
        "data": {
            "title": _clean_text(title, "다음 행동", required=True, max_length=500),
            "due_date": _normalize_date(due_date, "기한"),
            "assignee": _clean_text(assignee, "담당자", max_length=120),
            "notes": _clean_text(notes, "비고"),
            "source_consultation_id": source_id,
        },
    }
    _atomic_append_jsonl(_managed_path(folder, ACTION_HISTORY_FILE), event, "다음 행동 이력")
    return _action_states(folder)[action_id]


def complete_action(
    subject_dir: str | Path,
    action_id: str,
    *,
    completed_at: datetime | date | str | None = None,
    note: str = "",
) -> dict[str, Any]:
    folder = _validate_subject_dir(subject_dir)
    identifier = _validated_id(action_id, "다음 행동 ID")
    actions = _action_states(folder)
    if identifier not in actions:
        raise ValueError("다음 행동을 찾을 수 없습니다.")
    if actions[identifier]["status"] == "completed":
        raise ValueError("이미 완료된 다음 행동입니다.")
    event = {
        "event_id": uuid.uuid4().hex,
        "timestamp": _now_iso(),
        "action_id": identifier,
        "event_type": "completed",
        "data": {
            "completed_at": _normalize_datetime(completed_at or datetime.now().astimezone(), "완료일시", required=True),
            "note": _clean_text(note, "완료 메모"),
        },
    }
    _atomic_append_jsonl(_managed_path(folder, ACTION_HISTORY_FILE), event, "다음 행동 이력")
    return _action_states(folder)[identifier]


def postpone_action(
    subject_dir: str | Path,
    action_id: str,
    new_due_date: date | str,
    *,
    reason: str = "",
) -> dict[str, Any]:
    folder = _validate_subject_dir(subject_dir)
    identifier = _validated_id(action_id, "다음 행동 ID")
    actions = _action_states(folder)
    if identifier not in actions:
        raise ValueError("다음 행동을 찾을 수 없습니다.")
    action = actions[identifier]
    if action["status"] == "completed":
        raise ValueError("완료된 다음 행동은 연기할 수 없습니다.")
    new_date = _normalize_date(new_due_date, "새 기한", required=True)
    previous = str(action.get("due_date", ""))
    if previous and new_date <= previous:
        raise ValueError("새 기한은 기존 기한보다 늦어야 합니다.")
    event = {
        "event_id": uuid.uuid4().hex,
        "timestamp": _now_iso(),
        "action_id": identifier,
        "event_type": "postponed",
        "data": {
            "previous_due_date": previous,
            "new_due_date": new_date,
            "reason": _clean_text(reason, "연기 사유", max_length=2_000),
        },
    }
    _atomic_append_jsonl(_managed_path(folder, ACTION_HISTORY_FILE), event, "다음 행동 이력")
    return _action_states(folder)[identifier]


def list_action_history(subject_dir: str | Path, action_id: str | None = None) -> list[dict[str, Any]]:
    folder = _validate_subject_dir(subject_dir)
    events = _read_jsonl(_managed_path(folder, ACTION_HISTORY_FILE), "다음 행동 이력")
    if action_id is None:
        return events
    identifier = _validated_id(action_id, "다음 행동 ID")
    return [event for event in events if event.get("action_id") == identifier]


def list_actions(subject_dir: str | Path, *, status: str | None = None) -> list[dict[str, Any]]:
    folder = _validate_subject_dir(subject_dir)
    if status not in {None, "pending", "completed"}:
        raise ValueError("다음 행동 상태는 pending 또는 completed여야 합니다.")
    values = list(_action_states(folder).values())
    if status:
        values = [value for value in values if value["status"] == status]
    return sorted(values, key=lambda value: (value.get("due_date") or "9999-12-31", value["created_at"]))


def _append_entity_event(folder: Path, filename: str, label: str, event: Mapping[str, Any]) -> None:
    _atomic_append_jsonl(_managed_path(folder, filename), event, label)


def _entity_states(folder: Path, filename: str, label: str) -> dict[str, dict[str, Any]]:
    return _reduce_entities(_read_jsonl(_managed_path(folder, filename), label), label)


def create_goal(
    subject_dir: str | Path,
    title: str,
    *,
    measure: str = "",
    baseline: str = "",
    target: str = "",
    review_date: date | str | None = None,
    status: str = "계획",
    evidence: str = "",
) -> dict[str, Any]:
    folder = _validate_subject_dir(subject_dir)
    if status not in GOAL_STATUSES:
        raise ValueError("목표 상태가 올바르지 않습니다.")
    entity_id = uuid.uuid4().hex
    event = _new_event(
        entity_id,
        "created",
        {
            "title": _clean_text(title, "목표", required=True, max_length=500),
            "measure": _clean_text(measure, "측정 방법", max_length=2_000),
            "baseline": _clean_text(baseline, "시작 상태", max_length=2_000),
            "target": _clean_text(target, "목표 상태", max_length=2_000),
            "review_date": _normalize_date(review_date, "점검일"),
            "status": status,
            "evidence": _clean_text(evidence, "근거"),
        },
    )
    _append_entity_event(folder, GOAL_HISTORY_FILE, "목표 이력", event)
    return _entity_states(folder, GOAL_HISTORY_FILE, "목표 이력")[entity_id]


_GOAL_UPDATERS = {
    "title": lambda value: _clean_text(value, "목표", required=True, max_length=500),
    "measure": lambda value: _clean_text(value, "측정 방법", max_length=2_000),
    "baseline": lambda value: _clean_text(value, "시작 상태", max_length=2_000),
    "target": lambda value: _clean_text(value, "목표 상태", max_length=2_000),
    "review_date": lambda value: _normalize_date(value, "점검일"),
    "evidence": lambda value: _clean_text(value, "근거"),
}


def update_goal(subject_dir: str | Path, goal_id: str, **changes: Any) -> dict[str, Any]:
    folder = _validate_subject_dir(subject_dir)
    identifier = _validated_id(goal_id, "목표 ID")
    states = _entity_states(folder, GOAL_HISTORY_FILE, "목표 이력")
    if identifier not in states:
        raise ValueError("목표를 찾을 수 없습니다.")
    unknown = set(changes) - set(_GOAL_UPDATERS)
    if unknown:
        raise ValueError("수정할 수 없는 목표 항목입니다: " + ", ".join(sorted(unknown)))
    if not changes:
        raise ValueError("수정할 목표 내용이 없습니다.")
    normalized = {key: _GOAL_UPDATERS[key](value) for key, value in changes.items()}
    event = _new_event(identifier, "updated", normalized)
    _append_entity_event(folder, GOAL_HISTORY_FILE, "목표 이력", event)
    return _entity_states(folder, GOAL_HISTORY_FILE, "목표 이력")[identifier]


def set_goal_status(
    subject_dir: str | Path,
    goal_id: str,
    status: str,
    *,
    note: str = "",
) -> dict[str, Any]:
    folder = _validate_subject_dir(subject_dir)
    identifier = _validated_id(goal_id, "목표 ID")
    if identifier not in _entity_states(folder, GOAL_HISTORY_FILE, "목표 이력"):
        raise ValueError("목표를 찾을 수 없습니다.")
    if status not in GOAL_STATUSES:
        raise ValueError("목표 상태가 올바르지 않습니다.")
    event = _new_event(
        identifier,
        "status_changed",
        {"status": status, "note": _clean_text(note, "상태 변경 메모", max_length=2_000)},
    )
    _append_entity_event(folder, GOAL_HISTORY_FILE, "목표 이력", event)
    return _entity_states(folder, GOAL_HISTORY_FILE, "목표 이력")[identifier]


def list_goals(subject_dir: str | Path, *, status: str | None = None) -> list[dict[str, Any]]:
    folder = _validate_subject_dir(subject_dir)
    if status is not None and status not in GOAL_STATUSES:
        raise ValueError("목표 상태가 올바르지 않습니다.")
    values = list(_entity_states(folder, GOAL_HISTORY_FILE, "목표 이력").values())
    if status:
        values = [value for value in values if value.get("status") == status]
    return sorted(values, key=lambda value: value["created_at"])


def _validate_service_dates(value: Mapping[str, Any]) -> None:
    start = str(value.get("start_date", ""))
    end = str(value.get("end_date", ""))
    if start and end and start > end:
        raise ValueError("서비스 시작일은 종료일보다 늦을 수 없습니다.")


_SERVICE_UPDATERS = {
    "service_name": lambda value: _clean_text(value, "서비스명", required=True, max_length=500),
    "provider": lambda value: _clean_text(value, "제공기관", max_length=500),
    "start_date": lambda value: _normalize_date(value, "시작일"),
    "end_date": lambda value: _normalize_date(value, "종료일"),
    "frequency": lambda value: _clean_text(value, "제공 주기", max_length=500),
    "manager": lambda value: _clean_text(value, "서비스 담당자", max_length=120),
    "response": lambda value: _clean_text(value, "당사자 반응"),
    "next_review_date": lambda value: _normalize_date(value, "다음 점검일"),
    "notes": lambda value: _clean_text(value, "비고"),
}


def create_service_plan(
    subject_dir: str | Path,
    service_name: str,
    *,
    provider: str = "",
    start_date: date | str | None = None,
    end_date: date | str | None = None,
    frequency: str = "",
    manager: str = "",
    status: str = "계획",
    response: str = "",
    next_review_date: date | str | None = None,
    notes: str = "",
) -> dict[str, Any]:
    folder = _validate_subject_dir(subject_dir)
    if status not in SERVICE_STATUSES:
        raise ValueError("서비스 계획 상태가 올바르지 않습니다.")
    entity_id = uuid.uuid4().hex
    data = {
        "service_name": _SERVICE_UPDATERS["service_name"](service_name),
        "provider": _SERVICE_UPDATERS["provider"](provider),
        "start_date": _SERVICE_UPDATERS["start_date"](start_date),
        "end_date": _SERVICE_UPDATERS["end_date"](end_date),
        "frequency": _SERVICE_UPDATERS["frequency"](frequency),
        "manager": _SERVICE_UPDATERS["manager"](manager),
        "status": status,
        "response": _SERVICE_UPDATERS["response"](response),
        "next_review_date": _SERVICE_UPDATERS["next_review_date"](next_review_date),
        "notes": _SERVICE_UPDATERS["notes"](notes),
    }
    _validate_service_dates(data)
    _append_entity_event(folder, SERVICE_HISTORY_FILE, "서비스 계획 이력", _new_event(entity_id, "created", data))
    return _entity_states(folder, SERVICE_HISTORY_FILE, "서비스 계획 이력")[entity_id]


def update_service_plan(subject_dir: str | Path, service_id: str, **changes: Any) -> dict[str, Any]:
    folder = _validate_subject_dir(subject_dir)
    identifier = _validated_id(service_id, "서비스 계획 ID")
    states = _entity_states(folder, SERVICE_HISTORY_FILE, "서비스 계획 이력")
    if identifier not in states:
        raise ValueError("서비스 계획을 찾을 수 없습니다.")
    unknown = set(changes) - set(_SERVICE_UPDATERS)
    if unknown:
        raise ValueError("수정할 수 없는 서비스 항목입니다: " + ", ".join(sorted(unknown)))
    if not changes:
        raise ValueError("수정할 서비스 계획 내용이 없습니다.")
    normalized = {key: _SERVICE_UPDATERS[key](value) for key, value in changes.items()}
    merged = {**states[identifier], **normalized}
    _validate_service_dates(merged)
    _append_entity_event(
        folder, SERVICE_HISTORY_FILE, "서비스 계획 이력", _new_event(identifier, "updated", normalized)
    )
    return _entity_states(folder, SERVICE_HISTORY_FILE, "서비스 계획 이력")[identifier]


def set_service_plan_status(
    subject_dir: str | Path,
    service_id: str,
    status: str,
    *,
    note: str = "",
) -> dict[str, Any]:
    folder = _validate_subject_dir(subject_dir)
    identifier = _validated_id(service_id, "서비스 계획 ID")
    if identifier not in _entity_states(folder, SERVICE_HISTORY_FILE, "서비스 계획 이력"):
        raise ValueError("서비스 계획을 찾을 수 없습니다.")
    if status not in SERVICE_STATUSES:
        raise ValueError("서비스 계획 상태가 올바르지 않습니다.")
    event = _new_event(
        identifier,
        "status_changed",
        {"status": status, "note": _clean_text(note, "상태 변경 메모", max_length=2_000)},
    )
    _append_entity_event(folder, SERVICE_HISTORY_FILE, "서비스 계획 이력", event)
    return _entity_states(folder, SERVICE_HISTORY_FILE, "서비스 계획 이력")[identifier]


def list_service_plans(subject_dir: str | Path, *, status: str | None = None) -> list[dict[str, Any]]:
    folder = _validate_subject_dir(subject_dir)
    if status is not None and status not in SERVICE_STATUSES:
        raise ValueError("서비스 계획 상태가 올바르지 않습니다.")
    values = list(_entity_states(folder, SERVICE_HISTORY_FILE, "서비스 계획 이력").values())
    if status:
        values = [value for value in values if value.get("status") == status]
    return sorted(values, key=lambda value: value["created_at"])


def _as_date(value: Any) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return date.fromisoformat(str(value))
        except ValueError as exc:
            raise WorkflowError(f"저장된 날짜 형식이 올바르지 않습니다: {value}") from exc


def build_dashboard(
    root: str | Path,
    *,
    today: date | str | None = None,
    stale_days: int = 30,
    include_archived: bool = True,
) -> dict[str, Any]:
    """전체 대상자의 오늘 일정, 기한초과, 장기 미기록과 상태 집계를 만든다."""
    if isinstance(today, str):
        today_value = date.fromisoformat(_normalize_date(today, "기준일", required=True))
    elif isinstance(today, datetime):
        today_value = today.date()
    elif isinstance(today, date):
        today_value = today
    elif today is None:
        today_value = date.today()
    else:
        raise ValueError("기준일이 올바르지 않습니다.")
    if isinstance(stale_days, bool) or not isinstance(stale_days, int) or stale_days < 1:
        raise ValueError("미기록 기준일은 1 이상의 정수여야 합니다.")

    today_items: list[dict[str, Any]] = []
    overdue: list[dict[str, Any]] = []
    stale: list[dict[str, Any]] = []
    subject_summaries: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    status_counts: Counter[str] = Counter()

    for folder in list_subjects(root, include_archived=include_archived):
        try:
            info = load_subject_info(folder)
            subject_status = str(info.get("사례상태", "진행"))
            if subject_status not in SUBJECT_STATUSES:
                subject_status = "진행"
            status_counts[subject_status] += 1
            base = {
                "subject_id": folder.name,
                "subject_dir": str(folder),
                "name": str(info.get("대상자이름", folder.name)),
                "case_number": str(info.get("사례관리번호", "")),
                "manager": str(info.get("담당자", "")),
                "subject_status": subject_status,
                "important": bool(info.get("중요표시", False)),
            }
            consultations = list_consultations(folder, newest_first=True)
            actions = list_actions(folder)
            consultation_dates = [
                parsed for item in consultations
                if (parsed := _as_date(item.get("상담일시"))) is not None
            ]
            latest_consultation = max(consultation_dates, default=None)
            pending = [item for item in actions if item["status"] == "pending"]
            summary = {
                **base,
                "latest_consultation": latest_consultation.isoformat() if latest_consultation else "",
                "pending_action_count": len(pending),
                "overdue_action_count": 0,
                "today_item_count": 0,
            }

            # 종결·보관 사례는 상태 집계에는 포함하되 활성 업무 경고에서는 제외한다.
            if subject_status not in INACTIVE_SUBJECT_STATUSES:
                for action in pending:
                    due = _as_date(action.get("due_date"))
                    item = {**base, "item_type": "action", "action": action}
                    if due == today_value:
                        today_items.append(item)
                        summary["today_item_count"] += 1
                    elif due and due < today_value:
                        overdue.append(item)
                        summary["overdue_action_count"] += 1

                latest_next_date: date | None = None
                if consultations:
                    latest_next_date = _as_date(consultations[0].get("다음상담일"))
                if latest_next_date == today_value:
                    today_items.append(
                        {**base, "item_type": "consultation", "scheduled_date": latest_next_date.isoformat()}
                    )
                    summary["today_item_count"] += 1

                days_since = (today_value - latest_consultation).days if latest_consultation else None
                if latest_consultation is None or (days_since is not None and days_since >= stale_days):
                    stale.append(
                        {
                            **base,
                            "latest_consultation": latest_consultation.isoformat() if latest_consultation else "",
                            "days_since": days_since,
                            "reason": "no_record" if latest_consultation is None else "stale",
                        }
                    )
            subject_summaries.append(summary)
        except (WorkflowError, ValueError) as exc:
            errors.append({"subject_id": folder.name, "message": str(exc)})

    today_items.sort(key=lambda item: (not item["important"], item["name"], item["item_type"]))
    overdue.sort(key=lambda item: (item["action"].get("due_date", ""), not item["important"], item["name"]))
    stale.sort(key=lambda item: (item["days_since"] is None, -(item["days_since"] or 0), item["name"]))
    subject_summaries.sort(key=lambda item: (not item["important"], item["name"]))

    return {
        "as_of": today_value.isoformat(),
        "stale_days": stale_days,
        "counts": {
            "subjects": len(subject_summaries),
            "active_subjects": sum(
                item["subject_status"] not in INACTIVE_SUBJECT_STATUSES for item in subject_summaries
            ),
            "today": len(today_items),
            "overdue": len(overdue),
            "stale": len(stale),
            "errors": len(errors),
        },
        "status_counts": {status: status_counts.get(status, 0) for status in SUBJECT_STATUSES},
        "today": today_items,
        "overdue": overdue,
        "stale": stale,
        "subjects": subject_summaries,
        "errors": errors,
    }


# 의미가 분명한 다른 이름으로도 대시보드 API를 제공한다.
dashboard_summary = build_dashboard
