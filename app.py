"""사례관리 누적 맥락 에이전트 Streamlit 앱."""

from __future__ import annotations

import html
import difflib
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import streamlit as st

from scripts import consultation_ui, backup_manager, context_manager, document_manager, llm_client, vision, workflow_manager
from scripts.extractors import SUPPORTED_EXTENSIONS, extract_file


APP_TITLE = "사례 맥락 기록실"
UPLOAD_EXTENSIONS = sorted({suffix.lstrip(".") for suffix in SUPPORTED_EXTENSIONS} | {suffix.lstrip(".") for suffix in vision.IMAGE_EXTENSIONS})
CASE_STATUSES = ("접수", "진행", "점검", "종결 검토", "종결", "보관")
CONTACT_METHODS = ("방문", "내방", "전화", "온라인", "기관협의", "기타")


def _escape(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def _date_text(value: Any, empty: str = "기록 없음") -> str:
    raw = str(value or "").strip()
    if not raw:
        return empty
    try:
        return date.fromisoformat(raw[:10]).strftime("%Y.%m.%d")
    except ValueError:
        return raw[:16]


def _record_value(record: dict[str, Any], *keys: str, default: Any = "") -> Any:
    for key in keys:
        value = record.get(key)
        if value not in (None, "", []):
            return value
    return default


def _status_badge_class(status: str) -> str:
    if status in {"종결", "보관"}:
        return "case-badge--warning"
    if status in {"위험", "기한 초과"}:
        return "case-badge--danger"
    return "case-badge--active"


def _diff_summary(before: str, after: str) -> tuple[int, int, int, int]:
    changes = list(difflib.ndiff(before.splitlines(), after.splitlines()))
    added = sum(1 for line in changes if line.startswith("+ "))
    removed = sum(1 for line in changes if line.startswith("- "))
    needs_check = after.count("확인 필요")
    conflicts = after.count("[정보 상충")
    return added, removed, needs_check, conflicts


def _render_line_diff(before: str, after: str) -> None:
    rendered: list[str] = []
    for line in difflib.ndiff(before.splitlines(), after.splitlines()):
        prefix, value = line[:2], _escape(line[2:])
        if prefix == "+ ":
            css, marker = "case-diff-add", "+ "
        elif prefix == "- ":
            css, marker = "case-diff-remove", "− "
        elif prefix == "  ":
            css, marker = "case-diff-same", "  "
        else:
            continue
        rendered.append(f'<span class="case-diff-line {css}">{marker}{value or " "}</span>')
    st.markdown('<div class="case-diff">' + "".join(rendered) + "</div>", unsafe_allow_html=True)


@st.cache_data(show_spinner=False)
def _docx_bytes(subject_dir: str, document_path: str, modified_ns: int) -> bytes:
    del modified_ns  # 파일이 바뀌면 캐시 키가 달라지도록 인자로만 사용한다.
    return document_manager.export_document_to_docx(subject_dir, document_path)


def _apply_style() -> None:
    st.markdown(
        """
        <style>
        :root {
          --case-ink: #17323a;
          --case-muted: #5e716e;
          --case-green: #2f6855;
          --case-green-deep: #245343;
          --case-mint: #ddeae5;
          --case-fog: #edf3f0;
          --case-paper: #f7faf8;
          --case-white: #ffffff;
          --case-amber: #a76318;
          --case-amber-soft: #fff2dd;
          --case-danger: #a6403a;
          --case-danger-soft: #fbe9e7;
          --case-blue: #315f78;
          --case-line: #c8d5d1;
          --case-shadow: 0 10px 30px rgba(23, 50, 58, .07);
        }
        html, body, [class*="css"] {
          font-family: "Pretendard", "Noto Sans KR", "Malgun Gothic", sans-serif;
        }
        .stApp { background: var(--case-paper); color: var(--case-ink); }
        .block-container { max-width: 1440px; padding-top: 1.4rem; padding-bottom: 4rem; }
        h1, h2, h3 { color: var(--case-ink); letter-spacing: -0.035em; line-height: 1.35; }
        h1, .case-display { font-family: "KoPub Batang", "Noto Serif KR", "Batang", serif; font-weight: 700; }
        h2 { margin-top: 1.5rem; }
        p, li, label, input, textarea, button { font-size: 1rem; }
        [data-testid="stSidebar"] { background: #e8f0ed; border-right: 1px solid var(--case-line); }
        [data-testid="stSidebar"] > div:first-child { padding-top: 1.1rem; }
        [data-testid="stSidebar"] h1,
        [data-testid="stSidebar"] h2 { font-family: "KoPub Batang", "Noto Serif KR", "Batang", serif; }
        [data-testid="stSidebar"] [role="radiogroup"] label {
          border-radius: 8px; padding: .35rem .55rem; margin-bottom: .12rem;
        }
        [data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) {
          background: rgba(47, 104, 85, .11); color: var(--case-green-deep); font-weight: 750;
        }
        .case-brand { padding: .15rem .2rem 1rem; }
        .case-brand .case-display { font-size: 1.34rem; letter-spacing: -.04em; }
        .case-brand small { display: block; color: var(--case-muted); margin-top: .2rem; }
        .case-masthead { border-left: 5px solid var(--case-green); padding: .15rem 0 .3rem 1rem; margin: .25rem 0 1.25rem; }
        .case-masthead .eyebrow, .case-kicker {
          color: var(--case-green); font-family: "IBM Plex Mono", Consolas, monospace;
          font-size: .72rem; font-weight: 800; letter-spacing: .11em; text-transform: uppercase;
        }
        .case-masthead p { margin: .3rem 0 0; color: var(--case-muted); }
        .case-header {
          position: relative; overflow: hidden; background: var(--case-white);
          border: 1px solid var(--case-line); border-radius: 12px; padding: 1.25rem 1.35rem;
          box-shadow: var(--case-shadow); margin: .35rem 0 1.15rem;
        }
        .case-header::before {
          content: ""; position: absolute; left: 0; top: 0; bottom: 0; width: 6px;
          background: var(--case-green);
        }
        .case-header-top { display: flex; align-items: flex-start; justify-content: space-between; gap: 1rem; }
        .case-header h1 { font-size: 1.65rem; margin: .14rem 0 .24rem; }
        .case-header-meta { color: var(--case-muted); font-size: .94rem; }
        .case-stat-row { display: grid; grid-template-columns: repeat(4, minmax(120px, 1fr)); gap: .65rem; margin-top: 1rem; }
        .case-stat { background: var(--case-fog); border-radius: 8px; padding: .72rem .8rem; }
        .case-stat span { display: block; color: var(--case-muted); font-size: .76rem; margin-bottom: .16rem; }
        .case-stat strong { font-size: .98rem; color: var(--case-ink); }
        .case-badge { display: inline-flex; align-items: center; border-radius: 999px; padding: .28rem .62rem; font-size: .78rem; font-weight: 800; white-space: nowrap; }
        .case-badge--active { color: var(--case-green-deep); background: var(--case-mint); }
        .case-badge--warning { color: #75430d; background: var(--case-amber-soft); }
        .case-badge--danger { color: #7e302c; background: var(--case-danger-soft); }
        .case-slip { background: var(--case-fog); border: 1px solid var(--case-line); border-radius: 8px; padding: .82rem 1rem; margin: 0 0 1rem; }
        .case-slip strong { color: var(--case-green-deep); }
        .case-panel { background: var(--case-white); border: 1px solid var(--case-line); border-radius: 10px; padding: 1rem 1.05rem; margin-bottom: .8rem; }
        .case-panel h3 { margin: 0 0 .55rem; font-size: 1.03rem; }
        .case-thread { position: relative; margin: .2rem 0 .2rem .4rem; padding-left: 1.35rem; }
        .case-thread::before { content: ""; position: absolute; left: .28rem; top: .35rem; bottom: .2rem; width: 2px; background: var(--case-line); }
        .case-thread-item { position: relative; padding: 0 0 1.1rem .45rem; }
        .case-thread-item::before {
          content: ""; position: absolute; left: -1.16rem; top: .3rem; width: .62rem; height: .62rem;
          border-radius: 50%; background: var(--case-white); border: 3px solid var(--case-green);
        }
        .case-thread-item time { color: var(--case-green-deep); font-family: "IBM Plex Mono", Consolas, monospace; font-size: .76rem; font-weight: 800; }
        .case-thread-item strong { display: block; margin: .12rem 0; }
        .case-thread-item p { margin: .08rem 0; color: var(--case-muted); font-size: .92rem; }
        .case-empty { border: 1px dashed var(--case-line); border-radius: 10px; padding: 1.25rem; color: var(--case-muted); text-align: center; }
        .case-diff { font-family: "IBM Plex Mono", Consolas, monospace; font-size: .82rem; line-height: 1.55; }
        .case-diff-line { display: block; padding: .12rem .45rem; white-space: pre-wrap; overflow-wrap: anywhere; }
        .case-diff-add { background: #e5f2eb; border-left: 3px solid var(--case-green); }
        .case-diff-remove { background: var(--case-danger-soft); border-left: 3px solid var(--case-danger); text-decoration: line-through; }
        .case-diff-same { color: var(--case-muted); border-left: 3px solid transparent; }
        .case-privacy { display: flex; gap: .5rem; align-items: center; color: var(--case-muted); font-size: .78rem; padding: .55rem .1rem; }
        div[data-testid="stAlert"] { border-radius: 8px; }
        div[data-testid="stFileUploaderDropzone"] { border-color: var(--case-line); background: var(--case-white); border-radius: 10px; }
        div[data-testid="stForm"] { background: rgba(255,255,255,.7); border-color: var(--case-line); border-radius: 10px; }
        .stButton > button[kind="primary"] { background: var(--case-green); border-color: var(--case-green); color: white; }
        .stButton > button[kind="primary"]:hover { background: var(--case-green-deep); border-color: var(--case-green-deep); }
        .stButton > button, .stDownloadButton > button { border-radius: 7px; min-height: 2.7rem; font-weight: 700; }
        [data-baseweb="tab-list"] { gap: .25rem; border-bottom: 1px solid var(--case-line); }
        [data-baseweb="tab"] { min-height: 3rem; padding-left: .8rem; padding-right: .8rem; }
        [data-baseweb="tab-highlight"] { background-color: var(--case-green); }
        .history-line { border-left: 2px solid var(--case-line); padding: .05rem 0 1rem 1rem; margin-left: .35rem; }
        .history-line small { color: var(--case-muted); }
        :focus-visible { outline: 3px solid #d99a44 !important; outline-offset: 2px; }
        @media (max-width: 900px) {
          .case-stat-row { grid-template-columns: repeat(2, minmax(110px, 1fr)); }
          .case-header-top { display: block; }
          .case-header .case-badge { margin-top: .55rem; }
        }
        @media (max-width: 640px) {
          .block-container { padding-top: .75rem; }
          .case-masthead { margin-bottom: 1rem; }
          .case-stat-row { grid-template-columns: 1fr 1fr; }
          .case-header { padding: 1rem; }
        }
        @media (prefers-reduced-motion: reduce) { * { scroll-behavior: auto !important; transition: none !important; } }
        </style>
        """,
        unsafe_allow_html=True,
    )


def process_saved_file(path: str | Path, provider: Any) -> tuple[str, list[str], str]:
    """저장된 파일을 텍스트 또는 비전 경로로 처리한다.

    반환값은 ``(텍스트, 경고, 처리경로)``이다.
    """
    file_path = Path(path)
    suffix = file_path.suffix.lower()
    if vision.is_image(file_path):
        return vision.extract_image(file_path, provider), [], "비전 이미지"
    if suffix not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"지원하지 않는 파일 형식입니다: {suffix or '(확장자 없음)'}")
    result = extract_file(file_path)
    warnings = list(result.warnings)
    if suffix == ".pdf" and vision.is_effectively_empty(result.text):
        warnings.append("추출할 문자가 거의 없어 스캔 PDF로 판단하고 비전 분석했습니다.")
        return vision.extract_scanned_pdf(file_path, provider), warnings, "비전 PDF"
    if not result.text.strip():
        detail = " / ".join(warnings) if warnings else "텍스트를 찾지 못했습니다."
        raise ValueError(f"파일에서 분석할 텍스트를 추출하지 못했습니다. {detail}")
    return result.text, warnings, "로컬 텍스트 추출"


def _subject_caption(subject: Path) -> str:
    try:
        info = context_manager.load_subject_info(subject)
        case_number = info.get("사례관리번호", "번호 없음")
        status = info.get("사례상태", "진행")
        return f"{subject.name} · {case_number} · {status}"
    except context_manager.ContextError:
        return subject.name


def _create_subject_form() -> None:
    with st.sidebar.expander("새 대상자 만들기"):
        with st.form("create_subject", clear_on_submit=True):
            name = st.text_input("대상자 이름")
            case_number = st.text_input("사례번호")
            manager = st.text_input("담당자")
            extra_raw = st.text_area(
                "추가 비식별화 치환표 (선택)",
                placeholder='{"가족 이름": "가족1", "상세 주소": "상세주소"}',
                help="JSON 객체 형식으로 입력합니다.",
            )
            submitted = st.form_submit_button("대상자 만들기", type="primary", use_container_width=True)
        if submitted:
            try:
                extra = json.loads(extra_raw) if extra_raw.strip() else {}
                if not isinstance(extra, dict):
                    raise ValueError("추가 치환표는 JSON 객체여야 합니다.")
                created = context_manager.create_subject(name, case_number, manager, extra)
                st.session_state["selected_subject"] = created.name
                st.success(f"{created.name} 폴더를 만들었습니다.")
                st.rerun()
            except (ValueError, context_manager.ContextError, json.JSONDecodeError) as exc:
                st.error(str(exc))


def _sidebar_navigation() -> str:
    st.sidebar.markdown(
        '<div class="case-brand"><div class="case-display">사례 맥락 기록실</div>'
        '<small>사람의 변화와 다음 일을 잇는 기록</small></div>',
        unsafe_allow_html=True,
    )
    return st.sidebar.radio(
        "주요 메뉴",
        ("오늘의 업무", "대상자 기록", "전체 서류", "백업·설정"),
        label_visibility="collapsed",
        key="main_nav",
    )


def _provider_selector() -> str:
    names = {"ollama": "이 PC · Qwen 2.5 1.5B", "ollama-4b": "이 PC · Qwen 3 4B",
             "gemini": "외부 · Gemini", "openai": "외부 · OpenAI"}
    with st.sidebar.expander("AI 설정"):
        choice = st.selectbox("사용할 AI", tuple(names), format_func=names.get, key="ai_choice")
        if choice in llm_client.LOCAL_MODELS:
            st.caption("Ollama로 이 PC에서만 텍스트를 처리합니다. 실패해도 외부 AI로 전환하지 않습니다.")
        else:
            st.warning("외부 AI입니다. 실제 상담 자료는 보내지 마세요. 가상 자료로만 사용하세요.")
    st.sidebar.caption("선택한 AI · " + names[choice])
    return choice


def _analysis_label(provider: str, material: str) -> str:
    if provider in llm_client.LOCAL_MODELS:
        return f"{material}을 이 PC의 Ollama로 분석합니다."
    return f"가상 자료임을 확인하고 {material}을 외부 {provider}로 보내는 데 동의합니다."


def _select_subject() -> tuple[Path | None, str]:
    subjects = context_manager.list_subjects()
    if not subjects:
        st.sidebar.info("먼저 새 대상자를 만드세요.")
        _create_subject_form()
        return None, _provider_selector()
    search = st.sidebar.text_input(
        "대상자 찾기",
        placeholder="이름 또는 사례번호",
        key="subject_search",
    ).strip().casefold()
    filtered = []
    for subject in subjects:
        caption = _subject_caption(subject)
        if not search or search in caption.casefold():
            filtered.append(subject)
    if not filtered:
        st.sidebar.warning("검색 결과가 없습니다.")
        filtered = subjects
    names = [item.name for item in filtered]
    remembered = st.session_state.get("selected_subject")
    index = names.index(remembered) if remembered in names else 0
    selected = st.sidebar.selectbox("현재 대상자", filtered, index=index, format_func=_subject_caption)
    st.session_state["selected_subject"] = selected.name
    _create_subject_form()
    return selected, _provider_selector()


def _render_history(subject: Path) -> None:
    records = list(reversed(context_manager.read_history(subject, limit=8)))
    st.subheader("최근 갱신")
    if not records:
        st.caption("아직 갱신 이력이 없습니다. 첫 자료를 추가해 보세요.")
        return
    for record in records:
        st.markdown(
            f'<div class="history-line"><strong>{record.get("출처", "출처 미상")}</strong><br>'
            f'<small>{record.get("시각", "")} · {record.get("입력유형", "")} · '
            f'{record.get("제공자", "")} / {record.get("모델", "")} · '
            f'{record.get("결정", "자동 반영(이전 버전)")}</small></div>',
            unsafe_allow_html=True,
        )


def _case_header(subject: Path) -> None:
    info = context_manager.load_subject_info(subject)
    consultations = workflow_manager.list_consultations(subject, newest_first=True)
    actions = workflow_manager.list_actions(subject)
    open_actions = [item for item in actions if str(item.get("status", "open")) not in {"completed", "cancelled"}]
    latest = consultations[0] if consultations else {}
    last_contact = _record_value(latest, "consulted_at", "상담일시", "date")
    next_contact = _record_value(latest, "next_contact_date", "다음상담일")
    status = str(info.get("사례상태") or info.get("status") or "진행")
    manager = str(info.get("담당자") or "미지정")
    case_number = str(info.get("사례관리번호") or "번호 없음")
    important = bool(info.get("중요표시") or info.get("important"))
    badge_label = f"★ 중요 · {status}" if important else status
    st.markdown(
        '<section class="case-header">'
        '<div class="case-header-top"><div>'
        '<div class="case-kicker">CURRENT CASE FILE</div>'
        f'<h1>{_escape(info.get("대상자이름", subject.name))}</h1>'
        f'<div class="case-header-meta">사례번호 {_escape(case_number)}　·　담당자 {_escape(manager)}</div>'
        '</div>'
        f'<span class="case-badge {_status_badge_class(status)}">{_escape(badge_label)}</span></div>'
        '<div class="case-stat-row">'
        f'<div class="case-stat"><span>최근 상담</span><strong>{_escape(_date_text(last_contact))}</strong></div>'
        f'<div class="case-stat"><span>다음 상담</span><strong>{_escape(_date_text(next_contact, "미정"))}</strong></div>'
        f'<div class="case-stat"><span>남은 다음 행동</span><strong>{len(open_actions)}건</strong></div>'
        f'<div class="case-stat"><span>보관 원본</span><strong>{len(context_manager.list_source_files(subject))}건</strong></div>'
        '</div></section>',
        unsafe_allow_html=True,
    )


def _render_consultation_timeline(subject: Path, limit: int = 8) -> None:
    records = workflow_manager.list_consultations(subject, limit=limit, newest_first=True)
    if not records:
        st.markdown('<div class="case-empty">상담기록이 없습니다. 첫 상담기록을 작성해 보세요.</div>', unsafe_allow_html=True)
        return
    items: list[str] = []
    for record in records:
        consulted_at = _record_value(record, "consulted_at", "상담일시", "date")
        method = _record_value(record, "방식", "method", "상담방법", default="상담")
        facts = _record_value(record, "confirmed_facts", "확인사실", "facts")
        next_action = _record_value(record, "next_action", "다음행동")
        if not facts:
            facts = ("당사자 발언 · " + record["당사자발언"] if record.get("당사자발언")
                     else record.get("합의내용") or "확인된 사실 기록 없음")
        action_html = f'<p><b>다음 행동</b> · {_escape(next_action)}</p>' if next_action else ""
        items.append(
            '<div class="case-thread-item">'
            f'<time>{_escape(_date_text(consulted_at))}</time>'
            f'<strong>{_escape(method)}</strong>'
            f'<p>{_escape(facts)}</p>{action_html}</div>'
        )
    st.markdown('<div class="case-thread">' + "".join(items) + "</div>", unsafe_allow_html=True)


def _consultation_as_text(record: dict[str, Any]) -> str:
    lines = [
        "# 상담기록",
        f"- 상담일시: {record.get('상담일시', '')}",
        f"- 방식: {record.get('방식', '')}",
        f"- 장소: {record.get('장소', '') or '[확인 필요]'}",
        f"- 참석자: {', '.join(record.get('참석자', [])) or '[확인 필요]'}",
        "",
        "## 당사자 주요 발언",
        str(record.get("당사자발언", "") or "[확인 필요]"),
        "",
        "## 확인된 사실",
        str(record.get("확인사실", "") or "[확인 필요]"),
        "",
        "## 담당자 관찰",
        str(record.get("담당자관찰", "") or "[확인 필요]"),
        "",
        "## 제공·연계 서비스",
        ", ".join(record.get("제공서비스", [])) or "없음",
        "",
        "## 합의 내용",
        str(record.get("합의내용", "") or "[확인 필요]"),
        "",
        "## 다음 행동",
        str(record.get("다음행동", "") or "없음"),
        f"- 기한: {record.get('기한', '') or '미정'}",
        f"- 다음 상담일: {record.get('다음상담일', '') or '미정'}",
    ]
    return "\n".join(lines).strip()


def _consultation_tab(subject: Path, provider_name: str) -> None:
    st.markdown(
        '<div class="case-slip"><strong>상담 직후 3분 기록</strong> · 사실과 관찰을 나눠 적고, 합의한 다음 행동을 남깁니다.</div>',
        unsafe_allow_html=True,
    )
    version = f"consultation_version_{subject.name}"
    prefix = f"consult_{subject.name}_{st.session_state.get(version, 0)}_"
    notice = st.session_state.pop(f"contact_notice_{subject.name}", None)
    if notice:
        (st.warning if notice[0] else st.success)(notice[1])
    consultation_ui.transcript_panel(prefix, provider_name)
    date_col, time_col, method_col = st.columns(3)
    consulted_date = date_col.date_input("상담일", value=date.today(), key=prefix + "date")
    consulted_time = time_col.time_input("상담시간", value="now", key=prefix + "time", step=60)
    method = method_col.selectbox("상담 방법", CONTACT_METHODS, key=prefix + "method")
    place_col, attendees_col = st.columns(2)
    place = place_col.text_input("상담 장소", placeholder="예: 복지관 상담실", key=prefix + "place")
    attendees_raw = attendees_col.text_input("참석자", placeholder="쉼표로 구분", key=prefix + "people")
    client_words = st.text_area("당사자 주요 발언", height=110, placeholder="당사자가 직접 표현한 말과 욕구", key=prefix + "words")
    confirmed_facts = st.text_area("확인된 사실", height=120, placeholder="날짜, 사건, 서비스 이용 등 확인된 내용", key=prefix + "facts")
    observation = st.text_area("담당자 관찰", height=100, placeholder="사실과 구분해 관찰 내용을 기록", key=prefix + "observed")
    service_col, agreement_col = st.columns(2)
    services_raw = service_col.text_area("제공·연계 서비스", height=95, placeholder="쉼표로 구분", key=prefix + "services")
    agreement = agreement_col.text_area("합의한 내용", height=95, key=prefix + "agreement")
    next_action = st.text_input("다음 행동", placeholder="예: 주거복지센터에 연계 가능 여부 확인",
                                max_chars=500, key=prefix + "action")
    due_col, next_col = st.columns(2)
    due_date = due_col.date_input("행동 기한 (선택)", value=None, key=prefix + "due")
    next_date = next_col.date_input("다음 상담일 (선택)", value=None, key=prefix + "next")
    imported = bool(st.session_state.get(prefix + "imported"))
    reviewed = not imported or st.checkbox("원문과 화자, 현재 대상자를 대조했습니다.", key=prefix + "checked")
    local = provider_name in llm_client.LOCAL_MODELS
    pending = bool(st.session_state.get(_pending_key(subject)))
    if pending:
        st.info("자료·맥락에 검토 중인 제안이 있어 이번에는 기록만 저장할 수 있습니다.")
    if imported and not local:
        st.info("전사문을 가져온 상담은 외부 AI로 분석할 수 없습니다. 왼쪽에서 이 PC 모델을 선택하세요.")
    analyze = False
    if not pending and (local or not imported):
        analyze = st.checkbox("저장 후 맥락 검토안 만들기 · " + _analysis_label(provider_name, "상담기록과 기존 맥락"),
                              key=prefix + "analyze_" + provider_name)
    if st.button("상담기록 저장", type="primary", disabled=not reviewed, key=prefix + "save", use_container_width=True):
        if not consulted_date or not consulted_time:
            st.error("상담일과 시간을 입력하세요.")
            return
        record = {
            "상담일시": datetime.combine(consulted_date, consulted_time).astimezone().isoformat(timespec="minutes"),
            "방식": method,
            "장소": place.strip(),
            "참석자": [value.strip() for value in attendees_raw.split(",") if value.strip()],
            "당사자발언": client_words.strip(),
            "확인사실": confirmed_facts.strip(),
            "담당자관찰": observation.strip(),
            "제공서비스": [value.strip() for value in services_raw.split(",") if value.strip()],
            "합의내용": agreement.strip(),
            "다음행동": next_action.strip(),
            "기한": due_date.isoformat() if due_date else "",
            "다음상담일": next_date.isoformat() if next_date else "",
        }
        try:
            workflow_manager.save_consultation_and_action(subject, record)
        except (ValueError, workflow_manager.WorkflowError) as exc:
            st.error(str(exc))
            return
        st.session_state[version] = st.session_state.get(version, 0) + 1
        st.session_state.pop(prefix + "imported", None)
        notice = (False, "상담기록과 다음 행동을 저장했습니다." if next_action.strip() else "상담기록을 저장했습니다.")
        if analyze:
            try:
                with st.spinner("저장한 상담을 바탕으로 맥락을 검토하고 있습니다…"):
                    proposal = context_manager.prepare_context_update(
                        subject, _consultation_as_text(record), f"{consulted_date.isoformat()} {method} 상담기록",
                        llm_client.get_provider(provider_name), input_type="구조화 상담기록",
                        context_style="자유형", generate_change_review=True,
                    )
                st.session_state[_pending_key(subject)] = proposal
                st.session_state[_editor_key(subject)] = proposal["제안맥락"]
                notice = (False, "상담기록을 저장했습니다. 자료·맥락에서 검토안을 확인하세요.")
            except (ValueError, llm_client.LLMError, context_manager.ContextError) as exc:
                notice = (True, f"상담기록은 저장했습니다. 맥락 검토안은 만들지 못했습니다. {exc}")
        st.session_state[f"contact_notice_{subject.name}"] = notice
        st.rerun()

    st.divider()
    st.subheader("상담 흐름")
    _render_consultation_timeline(subject, limit=20)


def _render_actions(subject: Path, *, show_create: bool = True, limit: int | None = None) -> None:
    info = context_manager.load_subject_info(subject)
    if show_create:
        with st.expander("다음 행동 추가", expanded=not workflow_manager.list_actions(subject, status="pending")):
            with st.form(f"create_action_{subject.name}", clear_on_submit=True):
                title = st.text_input("할 일", placeholder="예: 주거복지센터에 연계 가능 여부 확인")
                due_col, assignee_col = st.columns(2)
                with due_col:
                    has_due = st.checkbox("기한 지정", value=True, key=f"action_due_enabled_{subject.name}")
                    due = st.date_input("기한", value=date.today() + timedelta(days=7), help="기한 지정에 체크하면 저장됩니다.")
                with assignee_col:
                    assignee = st.text_input("담당자", value=str(info.get("담당자", "")))
                notes = st.text_area("메모", height=80)
                create = st.form_submit_button("다음 행동 저장", type="primary", use_container_width=True)
            if create:
                try:
                    workflow_manager.create_action(
                        subject,
                        title,
                        due if has_due else None,
                        assignee=assignee,
                        notes=notes,
                    )
                    st.success("다음 행동을 저장했습니다.")
                    st.rerun()
                except (ValueError, workflow_manager.WorkflowError) as exc:
                    st.error(str(exc))
    actions = workflow_manager.list_actions(subject, status="pending")
    if limit is not None:
        actions = actions[:limit]
    if not actions:
        st.markdown('<div class="case-empty">남아 있는 다음 행동이 없습니다.</div>', unsafe_allow_html=True)
        return
    for action in actions:
        due_raw = str(action.get("due_date", ""))
        overdue = bool(due_raw and due_raw < date.today().isoformat())
        badge = "기한 초과" if overdue else (f"기한 {_date_text(due_raw, '미정')}" if due_raw else "기한 미정")
        with st.container(border=True):
            title_col, badge_col = st.columns((4, 1))
            with title_col:
                st.markdown(f"**{action.get('title', '')}**")
                details = [str(action.get("assignee", "")).strip(), str(action.get("notes", "")).strip()]
                st.caption(" · ".join(value for value in details if value) or "담당자·메모 없음")
            with badge_col:
                st.markdown(
                    f'<span class="case-badge {"case-badge--danger" if overdue else "case-badge--active"}">{_escape(badge)}</span>',
                    unsafe_allow_html=True,
                )
            complete_col, postpone_col = st.columns(2)
            with complete_col:
                if st.button("완료", key=f"complete_{subject.name}_{action['id']}", type="primary", use_container_width=True):
                    try:
                        workflow_manager.complete_action(subject, str(action["id"]))
                        st.rerun()
                    except (ValueError, workflow_manager.WorkflowError) as exc:
                        st.error(str(exc))
            with postpone_col:
                with st.popover("기한 연기", use_container_width=True):
                    minimum = date.today() + timedelta(days=1)
                    if due_raw:
                        try:
                            minimum = max(minimum, date.fromisoformat(due_raw) + timedelta(days=1))
                        except ValueError:
                            pass
                    new_due = st.date_input("새 기한", value=minimum, key=f"postpone_date_{action['id']}")
                    reason = st.text_input("연기 사유", key=f"postpone_reason_{action['id']}")
                    if st.button("새 기한 저장", key=f"postpone_save_{action['id']}", use_container_width=True):
                        try:
                            workflow_manager.postpone_action(subject, str(action["id"]), new_due, reason=reason)
                            st.rerun()
                        except (ValueError, workflow_manager.WorkflowError) as exc:
                            st.error(str(exc))


def _goals_services_tab(subject: Path) -> None:
    goal_tab, service_tab = st.tabs(("목표", "서비스 계획"))
    with goal_tab:
        st.caption("합의한 목표와 측정 방법을 구조화해 점검·평가 서류의 근거로 남깁니다.")
        with st.expander("목표 추가", expanded=not workflow_manager.list_goals(subject)):
            with st.form(f"create_goal_{subject.name}", clear_on_submit=True):
                title = st.text_input("목표", placeholder="예: 주 5회 이상 규칙적으로 식사하기")
                measure = st.text_input("확인 방법", placeholder="예: 주간 식사 횟수")
                base_col, target_col = st.columns(2)
                with base_col:
                    baseline = st.text_input("시작 상태", placeholder="예: 주 2~3회")
                with target_col:
                    target = st.text_input("목표 상태", placeholder="예: 주 5회")
                has_review = st.checkbox("점검일 지정", value=True, key=f"goal_review_enabled_{subject.name}")
                review_date = st.date_input("점검일", value=date.today() + timedelta(days=30), help="점검일 지정에 체크하면 저장됩니다.")
                evidence = st.text_area("합의·근거", height=80, placeholder="상담일 또는 원본자료")
                create_goal = st.form_submit_button("목표 저장", type="primary", use_container_width=True)
            if create_goal:
                try:
                    workflow_manager.create_goal(
                        subject,
                        title,
                        measure=measure,
                        baseline=baseline,
                        target=target,
                        review_date=review_date if has_review else None,
                        status="계획",
                        evidence=evidence,
                    )
                    st.success("목표를 저장했습니다.")
                    st.rerun()
                except (ValueError, workflow_manager.WorkflowError) as exc:
                    st.error(str(exc))
        goals = workflow_manager.list_goals(subject)
        if not goals:
            st.markdown('<div class="case-empty">등록한 목표가 없습니다.</div>', unsafe_allow_html=True)
        for goal in goals:
            label = f"{goal.get('title', '목표')} · {goal.get('status', '계획')}"
            with st.expander(label):
                st.markdown(
                    f"**시작 상태**　{goal.get('baseline') or '확인 필요'}  \n"
                    f"**목표 상태**　{goal.get('target') or '확인 필요'}  \n"
                    f"**확인 방법**　{goal.get('measure') or '확인 필요'}  \n"
                    f"**점검일**　{_date_text(goal.get('review_date'), '미정')}  \n"
                    f"**근거**　{goal.get('evidence') or '확인 필요'}"
                )
                with st.form(f"edit_goal_{goal['id']}"):
                    edited_title = st.text_input("목표 수정", value=str(goal.get("title", "")), key=f"goal_title_{goal['id']}")
                    edited_measure = st.text_input("확인 방법 수정", value=str(goal.get("measure", "")), key=f"goal_measure_{goal['id']}")
                    edited_baseline = st.text_input("시작 상태 수정", value=str(goal.get("baseline", "")), key=f"goal_baseline_{goal['id']}")
                    edited_target = st.text_input("목표 상태 수정", value=str(goal.get("target", "")), key=f"goal_target_{goal['id']}")
                    edited_evidence = st.text_area("근거 수정", value=str(goal.get("evidence", "")), key=f"goal_evidence_{goal['id']}")
                    current_status = str(goal.get("status", "계획"))
                    status_index = workflow_manager.GOAL_STATUSES.index(current_status) if current_status in workflow_manager.GOAL_STATUSES else 0
                    edited_status = st.selectbox("진행 상태", workflow_manager.GOAL_STATUSES, index=status_index, key=f"goal_status_{goal['id']}")
                    save_goal = st.form_submit_button("목표 변경사항 저장", type="primary", use_container_width=True)
                if save_goal:
                    try:
                        workflow_manager.update_goal(
                            subject,
                            str(goal["id"]),
                            title=edited_title,
                            measure=edited_measure,
                            baseline=edited_baseline,
                            target=edited_target,
                            evidence=edited_evidence,
                        )
                        if edited_status != current_status:
                            workflow_manager.set_goal_status(subject, str(goal["id"]), edited_status)
                        st.rerun()
                    except (ValueError, workflow_manager.WorkflowError) as exc:
                        st.error(str(exc))

    with service_tab:
        _service_plans_panel(subject)


def _open_subject(subject_name: str) -> None:
    st.session_state["selected_subject"] = subject_name
    st.session_state["main_nav"] = "대상자 기록"


def _dashboard_page() -> None:
    st.markdown(
        '<div class="case-masthead"><div class="eyebrow">TODAY DESK</div>'
        '<h1>오늘의 사례관리</h1><p>오늘 만나야 할 사람과 끝내야 할 일을 먼저 확인합니다.</p></div>',
        unsafe_allow_html=True,
    )
    try:
        snapshot = workflow_manager.build_dashboard(context_manager.SUBJECT_ROOT, today=date.today(), stale_days=30)
    except (ValueError, workflow_manager.WorkflowError) as exc:
        st.error(str(exc))
        return
    counts = snapshot.get("counts", {})
    metric_cols = st.columns(4)
    metric_cols[0].metric("진행 사례", counts.get("active_subjects", 0))
    metric_cols[1].metric("오늘 일정", counts.get("today", 0))
    metric_cols[2].metric("기한 초과", counts.get("overdue", 0))
    metric_cols[3].metric("30일 이상 미기록", counts.get("stale", 0))

    today_col, overdue_col = st.columns(2, gap="large")
    with today_col:
        st.subheader("오늘")
        today_items = snapshot.get("today", [])
        if not today_items:
            st.markdown('<div class="case-empty">오늘 예정된 상담이나 행동이 없습니다.</div>', unsafe_allow_html=True)
        for index, item in enumerate(today_items):
            with st.container(border=True):
                if item.get("item_type") == "action":
                    action = item.get("action", {})
                    st.markdown(f"**{item.get('name', '')} · {action.get('title', '다음 행동')}**")
                    st.caption(f"담당자 {item.get('manager') or '미지정'} · 오늘까지")
                    if st.button("완료", key=f"dashboard_today_complete_{index}_{action.get('id')}", use_container_width=True):
                        try:
                            workflow_manager.complete_action(item["subject_dir"], str(action["id"]))
                            st.rerun()
                        except (ValueError, workflow_manager.WorkflowError) as exc:
                            st.error(str(exc))
                else:
                    st.markdown(f"**{item.get('name', '')} · 상담 예정**")
                    st.caption(f"담당자 {item.get('manager') or '미지정'} · {item.get('scheduled_date', '')}")
    with overdue_col:
        st.subheader("기한이 지난 행동")
        overdue_items = snapshot.get("overdue", [])
        if not overdue_items:
            st.markdown('<div class="case-empty">기한이 지난 행동이 없습니다.</div>', unsafe_allow_html=True)
        for index, item in enumerate(overdue_items[:10]):
            action = item.get("action", {})
            with st.container(border=True):
                st.markdown(f"**{item.get('name', '')} · {action.get('title', '')}**")
                st.caption(f"기한 {_date_text(action.get('due_date'), '미정')} · 담당자 {action.get('assignee') or item.get('manager') or '미지정'}")
                if st.button("완료", key=f"dashboard_overdue_complete_{index}_{action.get('id')}", type="primary", use_container_width=True):
                    try:
                        workflow_manager.complete_action(item["subject_dir"], str(action["id"]))
                        st.rerun()
                    except (ValueError, workflow_manager.WorkflowError) as exc:
                        st.error(str(exc))

    st.divider()
    st.subheader("전체 대상자")
    filter_col, manager_col = st.columns(2)
    status_options = ("전체",) + workflow_manager.SUBJECT_STATUSES
    with filter_col:
        status_filter = st.selectbox("상태", status_options)
    managers = sorted({str(item.get("manager", "")).strip() for item in snapshot.get("subjects", []) if str(item.get("manager", "")).strip()})
    with manager_col:
        manager_filter = st.selectbox("담당자", ("전체", *managers))
    subjects = [
        item for item in snapshot.get("subjects", [])
        if (status_filter == "전체" or item.get("subject_status") == status_filter)
        and (manager_filter == "전체" or item.get("manager") == manager_filter)
    ]
    for index, item in enumerate(subjects):
        with st.container(border=True):
            name_col, status_col, contact_col, action_col, open_col = st.columns((2.2, 1, 1.2, 1.1, .8))
            with name_col:
                star = "★ " if item.get("important") else ""
                st.markdown(f"**{star}{item.get('name', '')}**")
                st.caption(f"{item.get('case_number') or '번호 없음'} · {item.get('manager') or '담당자 미지정'}")
            with status_col:
                st.caption("상태")
                st.markdown(str(item.get("subject_status", "진행")))
            with contact_col:
                st.caption("최근 상담")
                st.markdown(_date_text(item.get("latest_consultation")))
            with action_col:
                st.caption("남은 행동")
                overdue_count = int(item.get("overdue_action_count", 0))
                pending_count = int(item.get("pending_action_count", 0))
                st.markdown(f"{pending_count}건" + (f" / **초과 {overdue_count}**" if overdue_count else ""))
            with open_col:
                st.button(
                    "열기",
                    key=f"dashboard_open_{index}_{item.get('subject_id')}",
                    on_click=_open_subject,
                    args=(str(item.get("subject_id", "")),),
                    use_container_width=True,
                )
    if snapshot.get("errors"):
        with st.expander(f"읽지 못한 사례 {len(snapshot['errors'])}건"):
            for error in snapshot["errors"]:
                st.error(f"{error.get('subject_id', '')}: {error.get('message', '')}")


def _overview_tab(subject: Path) -> None:
    timeline_col, action_col = st.columns((1.35, 1), gap="large")
    with timeline_col:
        st.subheader("사례 흐름")
        _render_consultation_timeline(subject, limit=8)
    with action_col:
        st.subheader("다음 행동")
        _render_actions(subject, show_create=True, limit=5)
    latest_review = context_manager.read_latest_change_review(subject)
    if latest_review:
        st.divider()
        st.subheader("최근 변화 검토")
        st.caption("AI가 찾은 변화입니다. 담당자가 원문을 확인하기 전에는 확정하지 않습니다.")
        with st.container(border=True):
            st.markdown(latest_review)
    goals = workflow_manager.list_goals(subject)
    services = workflow_manager.list_service_plans(subject)
    summary_cols = st.columns(3)
    summary_cols[0].metric("진행 목표", sum(goal.get("status") in {"계획", "진행 중"} for goal in goals))
    summary_cols[1].metric("진행 서비스", sum(service.get("status") in {"계획", "진행 중"} for service in services))
    summary_cols[2].metric("저장 서류", len(document_manager.list_saved_documents(subject)))
    with st.expander("현재 대상자 맥락 전체 보기"):
        st.markdown(context_manager.read_context(subject))


def _subject_workspace(subject: Path, provider_name: str) -> None:
    _case_header(subject)
    pending_mark = " ●" if st.session_state.get(_pending_key(subject)) else ""
    overview_tab, consultation_tab, change_tab, materials_tab, goals_tab, document_tab, chat_tab = st.tabs(
        ("개요", "상담기록", "변화 추적", f"자료·맥락{pending_mark}", "목표·서비스", "서류", "질문")
    )
    with overview_tab:
        _overview_tab(subject)
    with consultation_tab:
        _consultation_tab(subject, provider_name)
    with change_tab:
        consultation_ui.change_tab(subject)
    with materials_tab:
        _materials_tab(subject, provider_name)
    with goals_tab:
        _goals_services_tab(subject)
    with document_tab:
        _document_tab(subject, provider_name)
    with chat_tab:
        _chat_tab(subject, provider_name)

def _service_plans_panel(subject: Path) -> None:
        st.caption("계획과 실제 제공 상태를 나누어 기록합니다.")
        info = context_manager.load_subject_info(subject)
        with st.expander("서비스 계획 추가", expanded=not workflow_manager.list_service_plans(subject)):
            with st.form(f"create_service_{subject.name}", clear_on_submit=True):
                service_name = st.text_input("서비스명", placeholder="예: 밑반찬 지원")
                provider_col, manager_col = st.columns(2)
                with provider_col:
                    provider = st.text_input("제공기관")
                with manager_col:
                    manager = st.text_input("담당자", value=str(info.get("담당자", "")))
                start_col, end_col, review_col = st.columns(3)
                with start_col:
                    start_date = st.date_input("시작일", value=date.today())
                with end_col:
                    has_end = st.checkbox("종료일 지정", key=f"service_end_enabled_{subject.name}")
                    end_date = st.date_input("종료일", value=date.today() + timedelta(days=90), help="종료일 지정에 체크하면 저장됩니다.")
                with review_col:
                    has_service_review = st.checkbox("점검일 지정", value=True, key=f"service_review_enabled_{subject.name}")
                    next_review = st.date_input("다음 점검일", value=date.today() + timedelta(days=30), help="다음 점검일 지정에 체크하면 저장됩니다.")
                frequency = st.text_input("제공 빈도", placeholder="예: 주 1회")
                notes = st.text_area("계획 메모", height=80)
                create_service = st.form_submit_button("서비스 계획 저장", type="primary", use_container_width=True)
            if create_service:
                try:
                    workflow_manager.create_service_plan(
                        subject,
                        service_name,
                        provider=provider,
                        start_date=start_date,
                        end_date=end_date if has_end else None,
                        frequency=frequency,
                        manager=manager,
                        status="계획",
                        next_review_date=next_review if has_service_review else None,
                        notes=notes,
                    )
                    st.success("서비스 계획을 저장했습니다.")
                    st.rerun()
                except (ValueError, workflow_manager.WorkflowError) as exc:
                    st.error(str(exc))
        services = workflow_manager.list_service_plans(subject)
        if not services:
            st.markdown('<div class="case-empty">등록한 서비스 계획이 없습니다.</div>', unsafe_allow_html=True)
        for service in services:
            label = f"{service.get('service_name', '서비스')} · {service.get('status', '계획')}"
            with st.expander(label):
                st.markdown(
                    f"**제공기관**　{service.get('provider') or '확인 필요'}  \n"
                    f"**기간**　{_date_text(service.get('start_date'), '미정')} ~ {_date_text(service.get('end_date'), '미정')}  \n"
                    f"**제공 빈도**　{service.get('frequency') or '확인 필요'}  \n"
                    f"**다음 점검일**　{_date_text(service.get('next_review_date'), '미정')}  \n"
                    f"**대상자 반응**　{service.get('response') or '아직 기록 없음'}"
                )
                with st.form(f"edit_service_{service['id']}"):
                    response = st.text_area("대상자 반응", value=str(service.get("response", "")), key=f"service_response_{service['id']}")
                    notes_value = st.text_area("메모", value=str(service.get("notes", "")), key=f"service_notes_{service['id']}")
                    current_status = str(service.get("status", "계획"))
                    status_index = workflow_manager.SERVICE_STATUSES.index(current_status) if current_status in workflow_manager.SERVICE_STATUSES else 0
                    status = st.selectbox("제공 상태", workflow_manager.SERVICE_STATUSES, index=status_index, key=f"service_status_{service['id']}")
                    save_service = st.form_submit_button("서비스 변경사항 저장", type="primary", use_container_width=True)
                if save_service:
                    try:
                        workflow_manager.update_service_plan(
                            subject,
                            str(service["id"]),
                            response=response,
                            notes=notes_value,
                        )
                        if status != current_status:
                            workflow_manager.set_service_plan_status(subject, str(service["id"]), status)
                        st.rerun()
                    except (ValueError, workflow_manager.WorkflowError) as exc:
                        st.error(str(exc))


def _pending_key(subject: Path) -> str:
    return f"pending_context_proposal_{subject.name}"


def _editor_key(subject: Path) -> str:
    return f"pending_context_editor_{subject.name}"


def _prepare_inputs(
    subject: Path,
    provider_name: str,
    uploads: list[Any],
    direct_text: str,
    context_style: str,
    generate_change_review: bool,
    direct_source_label: str = "직접입력",
    direct_input_type: str = "직접입력",
) -> None:
    provider = llm_client.get_provider(provider_name)
    extracted_parts: list[str] = []
    source_labels: list[str] = []
    input_types: list[str] = []
    failures: list[str] = []
    total = len(uploads) + (1 if direct_text.strip() else 0)
    progress = st.progress(0, text="자료 처리를 시작합니다.")
    completed = 0

    for upload in uploads:
        try:
            saved = context_manager.save_source_file(subject, upload.name, upload.getvalue())
            text, warnings, route = process_saved_file(saved, provider)
            extracted_parts.append(f"## 자료: {saved.name}\n\n{text}")
            source_labels.append(saved.name)
            input_types.append(route)
            if warnings:
                st.warning(f"{saved.name}: " + " / ".join(warnings))
        except Exception as exc:
            failures.append(f"{upload.name}: {exc}")
        completed += 1
        progress.progress((completed / total) * 0.65, text=f"{completed}/{total} 자료 처리")

    if direct_text.strip():
        try:
            extracted_parts.append(f"## 자료: {direct_source_label}\n\n{direct_text}")
            source_labels.append(direct_source_label)
            input_types.append(direct_input_type)
        except Exception as exc:
            failures.append(f"직접입력: {exc}")
        completed += 1
        progress.progress((completed / total) * 0.65, text=f"{completed}/{total} 자료 처리")

    if not extracted_parts:
        progress.empty()
        raise context_manager.ContextError("제안에 사용할 수 있는 자료가 없습니다. 추출 오류를 확인해 주세요.")
    source_label = ", ".join(source_labels[:3])
    if len(source_labels) > 3:
        source_label += f" 외 {len(source_labels) - 3}건"
    input_type = input_types[0] if len(set(input_types)) == 1 else "복합 자료"
    progress.progress(0.75, text="현재 맥락과 비교해 제안을 만드는 중입니다.")
    proposal = context_manager.prepare_context_update(
        subject,
        "\n\n".join(extracted_parts),
        source_label,
        provider,
        input_type=input_type,
        context_style=context_style,
        generate_change_review=generate_change_review,
    )
    st.session_state[_pending_key(subject)] = proposal
    st.session_state[_editor_key(subject)] = proposal["제안맥락"]
    progress.empty()
    st.success(f"자료 {len(extracted_parts)}건을 분석했습니다. 아래 제안을 확인한 뒤 반영 여부를 결정하세요.")
    for failure in failures:
        st.error(failure)


def _discard_pending_state(subject: Path) -> None:
    st.session_state.pop(_pending_key(subject), None)
    st.session_state.pop(_editor_key(subject), None)


def _render_pending_proposal(subject: Path) -> None:
    proposal = st.session_state.get(_pending_key(subject))
    if not proposal:
        return
    st.markdown("### 검토 대기 중인 대상자 맥락")
    st.warning("아직 현재 기록에 반영되지 않았습니다. 원문과 대조하고 필요한 문장을 고친 뒤 업데이트하세요.")
    st.caption(
        f"출처 · {proposal.get('출처', '출처 미상')}  |  형식 · {proposal.get('맥락형식', '')}  |  "
        f"모델 · {proposal.get('제공자', '')}/{proposal.get('모델', '')}"
    )
    current_edit = st.session_state.get(_editor_key(subject), proposal["제안맥락"])
    added, removed, needs_check, conflicts = _diff_summary(proposal.get("기존맥락", ""), current_edit)
    summary_cols = st.columns(4)
    summary_cols[0].metric("추가된 줄", added)
    summary_cols[1].metric("제외된 줄", removed)
    summary_cols[2].metric("확인 필요", needs_check)
    summary_cols[3].metric("정보 상충", conflicts)
    edit_tab, preview_tab, comparison_tab = st.tabs(("검토하고 수정", "문서처럼 보기", "달라진 내용"))
    with edit_tab:
        edited = st.text_area(
            "반영할 맥락 Markdown",
            key=_editor_key(subject),
            height=520,
            help="이 내용이 그대로 맥락.md에 저장됩니다. AI 문장을 자유롭게 삭제·수정·추가하세요.",
        )
    with preview_tab:
        st.markdown(st.session_state.get(_editor_key(subject), proposal["제안맥락"]))
    with comparison_tab:
        st.caption("초록색은 추가된 내용, 적갈색은 제외된 내용입니다.")
        _render_line_diff(proposal.get("기존맥락", ""), current_edit)
    if proposal.get("변화검토"):
        with st.expander("상충·목표 변화·위험·진전 검토 초안"):
            st.markdown(proposal["변화검토"])
    rejection_reason = st.text_input(
        "제외 사유 (선택)",
        key=f"proposal_rejection_reason_{subject.name}",
        placeholder="예: 원문 확인 후 다시 제안받을 예정",
    )
    apply_col, reject_col = st.columns(2)
    with apply_col:
        if st.button("검토한 내용으로 맥락 업데이트", type="primary", use_container_width=True):
            try:
                context_manager.apply_context_proposal(subject, proposal, edited)
                _discard_pending_state(subject)
                st.success("검토한 내용을 현재 맥락에 반영했습니다.")
                st.rerun()
            except (ValueError, context_manager.ContextError) as exc:
                st.error(str(exc))
    with reject_col:
        if st.button("제안 제외", use_container_width=True):
            try:
                context_manager.reject_context_proposal(subject, proposal, rejection_reason)
                _discard_pending_state(subject)
                st.info("제안을 미반영했습니다. 기존 맥락은 변경되지 않았습니다.")
                st.rerun()
            except context_manager.ContextError as exc:
                st.error(str(exc))


def _materials_tab(subject: Path, provider_name: str) -> None:
    st.markdown(
        '<div class="case-slip"><strong>1 자료 선택</strong>　→　<strong>2 전송 범위 확인</strong>　→　'
        '<strong>3 분석</strong>　→　<strong>4 검토·업데이트</strong></div>',
        unsafe_allow_html=True,
    )
    context_style = st.radio(
        "맥락 구성 방식",
        context_manager.CONTEXT_STYLES,
        horizontal=True,
        help="자유형은 기록의 흐름에 맞춰 구성을 바꾸고, 구조형은 다섯 개의 고정 섹션으로 정리합니다.",
    )
    if context_style == "자유형":
        st.caption("고정 목차 없이 삶의 흐름·관계·강점·변화를 자연스럽게 연결합니다. 사실과 제안 구분은 유지합니다.")
    else:
        st.caption("기본정보, 욕구·문제, 개입 이력, 개입방향, 확인 필요의 고정 목차를 유지합니다.")
    local = provider_name in llm_client.LOCAL_MODELS
    generate_change_review = st.checkbox(
        "기존 맥락과 새 자료에서 비교할 문장 찾기" if local else "이전 맥락과 비교해 상충·목표 변화·새 위험·진전을 검토",
        value=True,
        help="담당자가 확인 후 반영합니다.",
    )
    if local:
        st.caption("최근 맥락에서 최대 25문장을 대조하고 새 자료에서 최대 5문장을 발췌합니다. 확인 후 항목을 정리해 주세요.")
    elif generate_change_review:
        st.caption("자료 1건마다 AI를 2회 호출합니다: 누적 맥락 갱신 1회 + 변화 검토 1회.")
    uploads = st.file_uploader(
        "서류 또는 이미지",
        type=UPLOAD_EXTENSIONS,
        accept_multiple_files=True, key=f"materials_{subject.name}",
        help="PDF, DOCX, XLSX, HWPX, HWP, RTF, TXT, 이미지 등을 지원합니다.",
    )
    direct_text = st.text_area(
        "상담내용 또는 자유 메모 직접 입력", key=f"direct_{subject.name}",
        height=180,
        placeholder="상담일시와 확인된 사실을 입력하세요. 자료 속 추측과 사실은 구분해 주세요.",
    )
    has_visual = any(Path(upload.name).suffix.lower() in vision.IMAGE_EXTENSIONS for upload in uploads)
    # PDF는 로컬 추출 결과가 없을 때만 이미지 원본을 전송할 수 있다.
    has_pdf = any(Path(upload.name).suffix.lower() == ".pdf" for upload in uploads)
    if (has_visual or has_pdf) and provider_name in llm_client.LOCAL_MODELS:
        st.info("로컬 AI는 글자가 있는 PDF만 읽습니다. 이미지나 스캔 PDF의 내용은 텍스트로 입력하세요.")
    elif has_visual or has_pdf:
        st.warning(
            "이미지와 스캔 PDF는 로컬에서 글자를 비식별화할 수 없어 이미지 원본이 비전 API로 전송될 수 있습니다. "
            "기관의 개인정보 처리 기준과 제공자 보존 정책을 먼저 확인하세요."
        )
    consent = st.checkbox(
        _analysis_label(provider_name, "선택한 자료와 기존 맥락"),
        key=f"material_consent_{subject.name}_{provider_name}",
    )
    has_pending = bool(st.session_state.get(_pending_key(subject)))
    if has_pending:
        st.info("먼저 아래 반영 대기 제안을 수정·반영하거나 미반영해 주세요.")
    can_process = bool(uploads or direct_text.strip()) and consent and not has_pending
    if st.button("자료 분석하고 검토안 만들기", type="primary", disabled=not can_process, use_container_width=True):
        try:
            _prepare_inputs(
                subject,
                provider_name,
                list(uploads),
                direct_text,
                context_style,
                generate_change_review,
            )
        except (llm_client.LLMError, ValueError, context_manager.ContextError) as exc:
            st.error(str(exc))

    st.divider()
    _render_pending_proposal(subject)

    st.divider()
    latest_review = context_manager.read_latest_change_review(subject)
    st.subheader("AI 변화 제안")
    st.caption("이전 맥락과 가장 최근 자료의 차이를 검토한 초안입니다. 담당자가 확인하기 전에는 목표 변경으로 확정하지 않습니다.")
    if latest_review:
        with st.container(border=True):
            st.markdown(latest_review)
        past_reviews = context_manager.read_change_reviews(subject)
        if len(past_reviews) > 1:
            with st.expander(f"이전 변화 검토 {len(past_reviews) - 1}건"):
                for record in reversed(past_reviews[:-1]):
                    st.markdown(f"**{record.get('시각', '')} · {record.get('출처', '출처 미상')}**")
                    st.markdown(record.get("내용", ""))
                    st.divider()
    else:
        st.info("변화 검토가 아직 없습니다. 위 비교 옵션을 켜고 새 자료를 반영하면 여기에 제안이 나타납니다.")

    st.divider()
    left, right = st.columns((2, 1), gap="large")
    with left:
        st.subheader("현재 누적 맥락")
        st.markdown(context_manager.read_context(subject))
    with right:
        _render_history(subject)

    source_files = context_manager.list_source_files(subject)
    if source_files:
        with st.expander(f"보관된 원본자료 {len(source_files)}건"):
            st.caption("원본은 이 컴퓨터에만 보관됩니다. 내려받은 파일에도 개인정보가 포함될 수 있습니다.")
            for index, path in enumerate(source_files):
                name_col, download_col = st.columns((3, 1))
                with name_col:
                    st.markdown(f"**{path.name}**")
                    st.caption(f"{path.stat().st_size / 1024:.1f} KB · {datetime.fromtimestamp(path.stat().st_mtime).astimezone().strftime('%Y-%m-%d %H:%M')}")
                with download_col:
                    st.download_button(
                        "원본 내려받기",
                        data=path.read_bytes(),
                        file_name=path.name,
                        key=f"source_download_{subject.name}_{index}",
                        use_container_width=True,
                    )


def _chat_tab(subject: Path, provider_name: str) -> None:
    st.caption("답변은 현재 맥락만 근거로 합니다. 최종 개입 판단은 담당자가 원문과 대조해 결정하세요.")
    consent = st.checkbox(
        _analysis_label(provider_name, "상담·업무 기록, 맥락과 질문"),
        key=f"chat_consent_{subject.name}_{provider_name}",
    )
    history_key = f"chat_{subject.name}_{provider_name}"
    messages = st.session_state.setdefault(history_key, [])
    for message in messages:
        with st.chat_message(message["role"]):
            st.markdown(message["content"])
    prompt = st.chat_input("현재 욕구, 개입 이력, 다음 행동을 질문하세요", disabled=not consent)
    if prompt:
        messages.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)
        try:
            with st.chat_message("assistant"):
                with st.spinner("누적 맥락에서 근거를 찾는 중입니다…"):
                    provider = llm_client.get_provider(provider_name)
                    answer = context_manager.ask(subject, prompt, provider)
                    st.markdown(answer)
            messages.append({"role": "assistant", "content": answer})
        except (llm_client.LLMError, ValueError, context_manager.ContextError) as exc:
            st.error(str(exc))


def _document_pending_key(subject: Path) -> str:
    return f"pending_document_{subject.name}"


def _document_editor_key(subject: Path) -> str:
    return f"pending_document_editor_{subject.name}"


def _discard_document_state(subject: Path) -> None:
    st.session_state.pop(_document_pending_key(subject), None)
    st.session_state.pop(_document_editor_key(subject), None)


def _render_pending_document(subject: Path) -> None:
    proposal = st.session_state.get(_document_pending_key(subject))
    if not proposal:
        return
    st.subheader("검토 대기 중인 서류")
    st.warning("아직 저장되지 않았습니다. 원문과 대조하고 [확인 필요] 항목을 점검하세요.")
    st.caption(
        f"{proposal.get('서류제목', '')} · {proposal.get('제공자', '')}/{proposal.get('모델', '')} · "
        f"제안 {proposal.get('제안시각', '')}"
    )
    edit_tab, preview_tab = st.tabs(("검토하고 수정", "문서처럼 보기"))
    with edit_tab:
        edited = st.text_area(
            "저장할 서류 Markdown",
            key=_document_editor_key(subject),
            height=650,
            help="사실관계와 [확인 필요] 항목을 원문과 대조한 뒤 수정하세요.",
        )
    with preview_tab:
        st.markdown(st.session_state.get(_document_editor_key(subject), proposal["제안문서"]))
    st.download_button(
        "현재 편집본 내려받기 (.md)",
        data=st.session_state.get(_document_editor_key(subject), proposal["제안문서"]),
        file_name=f"{proposal.get('서류종류', '사례관리서류')}.md",
        mime="text/markdown",
        use_container_width=True,
    )
    reject_reason = st.text_input(
        "미저장 사유 (선택)",
        key=f"document_rejection_reason_{subject.name}",
        placeholder="예: 추가 상담 후 다시 작성 예정",
    )
    save_col, reject_col = st.columns(2)
    with save_col:
        if st.button("검토한 서류 저장", type="primary", use_container_width=True):
            try:
                destination = document_manager.save_document_proposal(subject, proposal, edited)
                _discard_document_state(subject)
                st.success(f"{destination.name}으로 저장했습니다.")
                st.rerun()
            except (ValueError, document_manager.DocumentError) as exc:
                st.error(str(exc))
    with reject_col:
        if st.button("초안 제외", use_container_width=True):
            try:
                document_manager.reject_document_proposal(subject, proposal, reject_reason)
                _discard_document_state(subject)
                st.info("초안을 저장하지 않았습니다. 현재 맥락과 기존 서류는 변경되지 않았습니다.")
                st.rerun()
            except document_manager.DocumentError as exc:
                st.error(str(exc))


def _document_tab(subject: Path, provider_name: str) -> None:
    st.markdown(
        '<div class="case-slip"><strong>작성 근거</strong> · 담당자가 반영한 현재 맥락만 사용 → '
        'AI 초안 → 원문 대조·수정 → 대상자 폴더 저장</div>',
        unsafe_allow_html=True,
    )
    type_labels = {key: spec["title"] for key, spec in document_manager.DOCUMENT_TYPES.items()}
    document_type = st.selectbox(
        "서류 종류",
        tuple(type_labels),
        format_func=lambda value: type_labels[value],
    )
    custom_title = ""
    if document_type == "자유서류":
        custom_title = st.text_input("자유 서류 제목", placeholder="예: 사례회의 요약서")
    use_period = st.checkbox("작성 대상 기간 지정", value=document_type in {"서비스계획점검", "평가보고서", "과정기록지"})
    period_start = period_end = None
    if use_period:
        start_col, end_col = st.columns(2)
        with start_col:
            period_start = st.date_input("시작일", value=date(date.today().year, 1, 1))
        with end_col:
            period_end = st.date_input("종료일", value=date.today())
    additional = st.text_area(
        "추가 작성 요청 (선택)", key=f"additional_{subject.name}",
        height=110,
        placeholder="예: 당사자의 강점과 최근 변화가 잘 드러나게 작성",
    )
    consent = st.checkbox(
        _analysis_label(provider_name, "승인 맥락과 서류 양식"),
        key=f"document_consent_{subject.name}_{provider_name}",
    )
    has_pending = bool(st.session_state.get(_document_pending_key(subject)))
    if has_pending:
        st.info("먼저 아래 저장 대기 초안을 저장하거나 미저장해 주세요.")
    can_generate = consent and not has_pending and (document_type != "자유서류" or bool(custom_title.strip()))
    if st.button("서류 검토안 만들기", type="primary", disabled=not can_generate, use_container_width=True):
        try:
            provider = llm_client.get_provider(provider_name)
            with st.spinner("승인된 맥락을 양식에 맞춰 작성하는 중입니다…"):
                proposal = document_manager.prepare_document(
                    subject,
                    document_type,
                    provider,
                    period_start=period_start,
                    period_end=period_end,
                    custom_title=custom_title,
                    additional_instructions=additional,
                )
            st.session_state[_document_pending_key(subject)] = proposal
            st.session_state[_document_editor_key(subject)] = proposal["제안문서"]
            st.success("서류 초안을 만들었습니다. 아래에서 검토한 뒤 저장 여부를 결정하세요.")
        except (ValueError, llm_client.LLMError, document_manager.DocumentError, context_manager.ContextError) as exc:
            st.error(str(exc))

    st.divider()
    _render_pending_document(subject)

    st.divider()
    st.subheader("저장된 서류")
    saved_documents = document_manager.list_saved_documents(subject)
    if not saved_documents:
        st.caption("아직 저장한 서류가 없습니다.")
    for index, path in enumerate(saved_documents):
        name_col, markdown_col, docx_col = st.columns((3, 1, 1))
        with name_col:
            st.markdown(f"**{path.name}**")
            st.caption(datetime.fromtimestamp(path.stat().st_mtime).astimezone().strftime("%Y-%m-%d %H:%M"))
        with markdown_col:
            st.download_button(
                "Markdown",
                data=path.read_bytes(),
                file_name=path.name,
                mime="text/markdown",
                key=f"saved_document_md_{subject.name}_{index}",
                use_container_width=True,
            )
        with docx_col:
            try:
                docx_data = _docx_bytes(str(subject), str(path), path.stat().st_mtime_ns)
                st.download_button(
                    "DOCX",
                    data=docx_data,
                    file_name=f"{path.stem}.docx",
                    mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    key=f"saved_document_docx_{subject.name}_{index}",
                    use_container_width=True,
                )
            except document_manager.DocumentError as exc:
                st.caption(str(exc))


def _all_documents_page() -> None:
    st.markdown(
        '<div class="case-masthead"><div class="eyebrow">DOCUMENT CABINET</div>'
        '<h1>전체 서류함</h1><p>대상자별로 검토해 저장한 문서를 한곳에서 찾습니다.</p></div>',
        unsafe_allow_html=True,
    )
    query = st.text_input("서류 찾기", placeholder="대상자, 사례번호 또는 파일명").strip().casefold()
    rows: list[tuple[Path, Path, dict[str, Any]]] = []
    for subject in context_manager.list_subjects():
        info = context_manager.load_subject_info(subject)
        for document in document_manager.list_saved_documents(subject):
            haystack = " ".join(
                (subject.name, str(info.get("대상자이름", "")), str(info.get("사례관리번호", "")), document.name)
            ).casefold()
            if not query or query in haystack:
                rows.append((subject, document, info))
    rows.sort(key=lambda row: row[1].stat().st_mtime, reverse=True)
    if not rows:
        st.markdown('<div class="case-empty">조건에 맞는 저장 서류가 없습니다.</div>', unsafe_allow_html=True)
        return
    st.caption(f"저장 서류 {len(rows)}건")
    for index, (subject, path, info) in enumerate(rows):
        with st.container(border=True):
            name_col, md_col, docx_col = st.columns((3, 1, 1))
            with name_col:
                st.markdown(f"**{path.name}**")
                st.caption(
                    f"{info.get('대상자이름', subject.name)} · {info.get('사례관리번호', '번호 없음')} · "
                    f"{datetime.fromtimestamp(path.stat().st_mtime).astimezone().strftime('%Y-%m-%d %H:%M')}"
                )
            with md_col:
                st.download_button(
                    "Markdown",
                    data=path.read_bytes(),
                    file_name=path.name,
                    key=f"all_doc_md_{index}_{subject.name}",
                    use_container_width=True,
                )
            with docx_col:
                try:
                    st.download_button(
                        "DOCX",
                        data=_docx_bytes(str(subject), str(path), path.stat().st_mtime_ns),
                        file_name=f"{path.stem}.docx",
                        mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        key=f"all_doc_docx_{index}_{subject.name}",
                        use_container_width=True,
                    )
                except document_manager.DocumentError as exc:
                    st.caption(str(exc))


def _backup_settings_page(subject: Path | None) -> None:
    st.markdown(
        '<div class="case-masthead"><div class="eyebrow">LOCAL SAFETY</div>'
        '<h1>백업·설정</h1><p>실제 사례자료는 GitHub가 아닌 암호화 백업으로 이동합니다.</p></div>',
        unsafe_allow_html=True,
    )
    st.warning(
        "백업 파일에는 개인정보가 포함됩니다. 충분히 긴 암호를 사용하고 기관에서 승인한 저장매체로만 이동하세요. "
        "백업 암호는 파일과 같은 곳에 보관하지 마세요."
    )
    st.caption(f"로컬 자료 저장 위치 · {context_manager.SUBJECT_ROOT}")
    export_tab, import_tab, case_tab = st.tabs(("암호화 내보내기", "암호화 가져오기", "대상자 설정"))
    with export_tab:
        if subject is None:
            st.info("내보낼 대상자를 먼저 만드세요.")
        else:
            info = context_manager.load_subject_info(subject)
            st.markdown(f"**내보낼 대상자** · {info.get('대상자이름', subject.name)} / {info.get('사례관리번호', '')}")
            with st.form(f"backup_export_{subject.name}"):
                password = st.text_input("백업 암호", type="password", help="12자 이상의 문장형 암호를 권장합니다.")
                password_again = st.text_input("백업 암호 확인", type="password")
                export_requested = st.form_submit_button("암호화 백업 만들기", type="primary", use_container_width=True)
            if export_requested:
                if password != password_again:
                    st.error("두 암호가 일치하지 않습니다.")
                elif len(password) < 12:
                    st.error("백업 암호는 12자 이상으로 입력하세요.")
                else:
                    try:
                        with st.spinner("대상자 자료를 암호화하는 중입니다…"):
                            payload, metadata = backup_manager.export_subject_bytes(subject, password)
                        st.session_state[f"backup_payload_{subject.name}"] = payload
                        st.session_state[f"backup_meta_{subject.name}"] = metadata
                        st.success(f"{metadata.get('file_count', 0)}개 파일을 암호화했습니다.")
                    except backup_manager.BackupError as exc:
                        st.error(str(exc))
            payload = st.session_state.get(f"backup_payload_{subject.name}")
            metadata = st.session_state.get(f"backup_meta_{subject.name}", {})
            if payload:
                st.download_button(
                    "암호화 백업 내려받기 (.cmbak)",
                    data=payload,
                    file_name=f"{subject.name}_{date.today().isoformat()}.cmbak",
                    mime="application/octet-stream",
                    use_container_width=True,
                    key=f"backup_download_{subject.name}",
                )
                st.caption(
                    f"파일 {metadata.get('file_count', 0)}개 · 원본 크기 {metadata.get('total_bytes', 0) / 1024:.1f} KB"
                )
    with import_tab:
        uploaded = st.file_uploader("암호화 백업 파일", type=("cmbak",), key="backup_import_file")
        import_password = st.text_input("백업 암호", type="password", key="backup_import_password")
        conflict_label = st.radio(
            "같은 대상자 폴더가 있을 때",
            ("가져오지 않고 중단", "새 번호와 이름으로 가져오기"),
            horizontal=True,
        )
        if st.button("백업 확인하고 가져오기", type="primary", disabled=uploaded is None or not import_password, use_container_width=True):
            try:
                with st.spinner("암호와 파일 무결성을 확인하는 중입니다…"):
                    result = backup_manager.import_subject(
                        uploaded.getvalue(),
                        context_manager.SUBJECT_ROOT,
                        import_password,
                        on_conflict="error" if conflict_label.startswith("가져오지") else "rename",
                    )
                st.success(f"{result.get('subject_name', '대상자')} 자료를 안전하게 가져왔습니다.")
                st.session_state["selected_subject"] = Path(str(result.get("destination_path", ""))).name
                st.rerun()
            except backup_manager.BackupAuthenticationError:
                st.error("암호가 맞지 않거나 백업 파일이 변경되었습니다.")
            except backup_manager.BackupError as exc:
                st.error(str(exc))
    with case_tab:
        if subject is None:
            st.info("설정할 대상자가 없습니다.")
            return
        info = context_manager.load_subject_info(subject)
        current_status = str(info.get("사례상태") or "진행")
        status_index = CASE_STATUSES.index(current_status) if current_status in CASE_STATUSES else 0
        with st.form(f"case_settings_{subject.name}"):
            name_col, number_col = st.columns(2)
            with name_col:
                display_name = st.text_input("대상자 이름", value=str(info.get("대상자이름", "")))
            with number_col:
                case_number = st.text_input("사례번호", value=str(info.get("사례관리번호", "")))
            manager = st.text_input("담당자", value=str(info.get("담당자", "")))
            status = st.selectbox("사례 상태", CASE_STATUSES, index=status_index)
            important = st.checkbox("중요 사례로 표시", value=bool(info.get("중요표시", False)))
            save_settings = st.form_submit_button("대상자 설정 저장", type="primary", use_container_width=True)
        if save_settings:
            try:
                workflow_manager.update_subject_info(
                    subject,
                    name=display_name,
                    case_number=case_number,
                    manager=manager,
                    status=status,
                    important=important,
                )
                st.success("대상자 설정을 저장했습니다.")
                st.rerun()
            except (ValueError, workflow_manager.WorkflowError, context_manager.ContextError) as exc:
                st.error(str(exc))
        with st.expander("사례 보관"):
            st.caption("삭제하지 않고 보관 상태로 전환합니다. 기록과 원본은 그대로 유지됩니다.")
            reason = st.text_input("보관 사유", key=f"archive_reason_{subject.name}")
            confirm_archive = st.checkbox("이 사례를 보관 상태로 전환합니다.", key=f"archive_confirm_{subject.name}")
            if st.button("사례 보관", disabled=not confirm_archive, key=f"archive_subject_{subject.name}"):
                try:
                    workflow_manager.archive_subject(subject, reason=reason)
                    st.success("사례를 보관 상태로 전환했습니다.")
                    st.rerun()
                except (ValueError, workflow_manager.WorkflowError) as exc:
                    st.error(str(exc))


def main() -> None:
    st.set_page_config(page_title=APP_TITLE, page_icon="🗂️", layout="wide", initial_sidebar_state="expanded")
    _apply_style()
    page = _sidebar_navigation()
    subject, provider_name = _select_subject()
    if page == "오늘의 업무":
        _dashboard_page()
        return
    if page == "전체 서류":
        _all_documents_page()
        return
    if page == "백업·설정":
        _backup_settings_page(subject)
        return
    if subject is None:
        st.markdown(
            '<div class="case-masthead"><div class="eyebrow">CASE WORKSPACE</div>'
            '<h1>대상자 기록</h1><p>왼쪽 ‘새 대상자 만들기’에서 첫 사례를 등록하세요.</p></div>',
            unsafe_allow_html=True,
        )
        st.info("대상자를 등록하면 상담기록, 맥락, 목표, 서비스와 서류를 한곳에서 관리할 수 있습니다.")
        return
    try:
        _subject_workspace(subject, provider_name)
    except (ValueError, context_manager.ContextError, workflow_manager.WorkflowError) as exc:
        st.error(f"대상자 기록을 열 수 없습니다. {exc}")
        st.caption("원본 폴더를 직접 수정하지 말고 암호화 백업 또는 변경 이력을 확인하세요.")


if __name__ == "__main__":
    main()
