"""사례관리 누적 맥락 에이전트 Streamlit 앱."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

import streamlit as st

from scripts import context_manager, document_manager, llm_client, vision
from scripts.extractors import SUPPORTED_EXTENSIONS, extract_file


APP_TITLE = "사례 맥락 기록실"
UPLOAD_EXTENSIONS = sorted({suffix.lstrip(".") for suffix in SUPPORTED_EXTENSIONS} | {suffix.lstrip(".") for suffix in vision.IMAGE_EXTENSIONS})


def _apply_style() -> None:
    st.markdown(
        """
        <style>
        :root {
          --case-ink: #18333b;
          --case-green: #2e6653;
          --case-fog: #eef4f1;
          --case-paper: #fcfdfb;
          --case-amber: #b76f18;
          --case-line: #bfd0c8;
        }
        .stApp { background: var(--case-paper); color: var(--case-ink); }
        h1, h2, h3 { color: var(--case-ink); letter-spacing: -0.035em; }
        h1 { font-family: "KoPub Batang", "Noto Serif KR", serif; font-weight: 700; }
        [data-testid="stSidebar"] { background: #e9f0ed; border-right: 1px solid var(--case-line); }
        [data-testid="stSidebar"] h2 { font-family: "KoPub Batang", "Noto Serif KR", serif; }
        .case-masthead { border-left: 5px solid var(--case-green); padding: .25rem 0 .35rem 1rem; margin: .25rem 0 1.5rem; }
        .case-masthead .eyebrow { color: var(--case-green); font-size: .72rem; font-weight: 800; letter-spacing: .14em; text-transform: uppercase; }
        .case-masthead p { margin: .35rem 0 0; color: #536862; }
        .case-slip { background: var(--case-fog); border: 1px solid var(--case-line); padding: .8rem 1rem; margin: 0 0 1rem; }
        .case-slip strong { color: var(--case-green); }
        div[data-testid="stAlert"] { border-radius: 3px; }
        div[data-testid="stFileUploaderDropzone"] { border-color: var(--case-line); background: #f7faf8; }
        .stButton > button[kind="primary"] { background: var(--case-green); border-color: var(--case-green); }
        .stButton > button { border-radius: 3px; }
        .history-line { border-left: 2px solid var(--case-line); padding: .05rem 0 1rem 1rem; margin-left: .35rem; }
        .history-line small { color: #657a73; }
        :focus-visible { outline: 3px solid #d99a44 !important; outline-offset: 2px; }
        @media (max-width: 640px) { .case-masthead { margin-bottom: 1rem; } }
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
        return f"{subject.name} · {case_number}"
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


def _select_subject() -> tuple[Path | None, str]:
    st.sidebar.header("작업 서랍")
    provider_name = st.sidebar.selectbox(
        "AI 제공자",
        ("gemini", "openai"),
        format_func=lambda value: "Gemini" if value == "gemini" else "OpenAI",
    )
    subjects = context_manager.list_subjects()
    if not subjects:
        st.sidebar.info("먼저 새 대상자를 만드세요.")
        _create_subject_form()
        return None, provider_name
    names = [item.name for item in subjects]
    remembered = st.session_state.get("selected_subject")
    index = names.index(remembered) if remembered in names else 0
    selected = st.sidebar.selectbox("대상자", subjects, index=index, format_func=_subject_caption)
    st.session_state["selected_subject"] = selected.name
    _create_subject_form()
    st.sidebar.caption("자료와 맥락은 이 컴퓨터의 대상자 폴더에만 저장됩니다.")
    return selected, provider_name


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
    st.markdown("### 반영 대기 중인 맥락 제안")
    st.warning("아직 현재 맥락에 저장되지 않았습니다. 아래 내용을 직접 고친 뒤 반영하거나 미반영할 수 있습니다.")
    st.caption(
        f"출처 · {proposal.get('출처', '출처 미상')}  |  형식 · {proposal.get('맥락형식', '')}  |  "
        f"모델 · {proposal.get('제공자', '')}/{proposal.get('모델', '')}"
    )
    edit_tab, preview_tab, comparison_tab = st.tabs(("직접 수정", "제안 미리보기", "변경 전과 비교"))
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
        before, after = st.columns(2, gap="large")
        with before:
            st.markdown("**변경 전**")
            st.markdown(proposal.get("기존맥락", ""))
        with after:
            st.markdown("**현재 편집본**")
            st.markdown(st.session_state.get(_editor_key(subject), proposal["제안맥락"]))
    if proposal.get("변화검토"):
        with st.expander("상충·목표 변화·위험·진전 검토 초안"):
            st.markdown(proposal["변화검토"])
    rejection_reason = st.text_input(
        "미반영 사유 (선택)",
        key=f"proposal_rejection_reason_{subject.name}",
        placeholder="예: 원문 확인 후 다시 제안받을 예정",
    )
    apply_col, reject_col = st.columns(2)
    with apply_col:
        if st.button("수정 내용 반영", type="primary", use_container_width=True):
            try:
                context_manager.apply_context_proposal(subject, proposal, edited)
                _discard_pending_state(subject)
                st.success("검토한 내용을 현재 맥락에 반영했습니다.")
                st.rerun()
            except (ValueError, context_manager.ContextError) as exc:
                st.error(str(exc))
    with reject_col:
        if st.button("이번 제안 미반영", use_container_width=True):
            try:
                context_manager.reject_context_proposal(subject, proposal, rejection_reason)
                _discard_pending_state(subject)
                st.info("제안을 미반영했습니다. 기존 맥락은 변경되지 않았습니다.")
                st.rerun()
            except context_manager.ContextError as exc:
                st.error(str(exc))


def _materials_tab(subject: Path, provider_name: str) -> None:
    st.markdown(
        '<div class="case-slip"><strong>처리 순서</strong> · 원본 보관 → 로컬 텍스트 추출 → '
        '직접 식별자 토큰화 → AI 맥락 제안 → 담당자 검토·반영</div>',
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
    generate_change_review = st.checkbox(
        "이전 맥락과 비교해 상충·목표 변화·새 위험·진전을 검토",
        value=True,
        help="맥락 갱신과 별도로 AI 비교 분석을 한 번 더 호출합니다. 제안은 자동 확정되지 않습니다.",
    )
    if generate_change_review:
        st.caption("자료 1건마다 AI를 2회 호출합니다: 누적 맥락 갱신 1회 + 변화 검토 1회.")
    uploads = st.file_uploader(
        "서류 또는 이미지",
        type=UPLOAD_EXTENSIONS,
        accept_multiple_files=True,
        help="PDF, DOCX, XLSX, HWPX, HWP, RTF, TXT, 이미지 등을 지원합니다.",
    )
    direct_text = st.text_area(
        "상담내용 또는 자유 메모 직접 입력",
        height=180,
        placeholder="상담일시와 확인된 사실을 입력하세요. 자료 속 추측과 사실은 구분해 주세요.",
    )
    has_visual = any(Path(upload.name).suffix.lower() in vision.IMAGE_EXTENSIONS for upload in uploads)
    # PDF는 로컬 추출 결과가 없을 때만 이미지 원본을 전송할 수 있다.
    has_pdf = any(Path(upload.name).suffix.lower() == ".pdf" for upload in uploads)
    if has_visual or has_pdf:
        st.warning(
            "이미지와 스캔 PDF는 로컬에서 글자를 비식별화할 수 없어 이미지 원본이 비전 API로 전송될 수 있습니다. "
            "기관의 개인정보 처리 기준과 제공자 보존 정책을 먼저 확인하세요."
        )
    consent = st.checkbox(
        f"외부 전송 범위를 확인했으며 {provider_name} API로 분석하는 데 동의합니다.",
        key=f"material_consent_{subject.name}_{provider_name}",
    )
    has_pending = bool(st.session_state.get(_pending_key(subject)))
    if has_pending:
        st.info("먼저 아래 반영 대기 제안을 수정·반영하거나 미반영해 주세요.")
    can_process = bool(uploads or direct_text.strip()) and consent and not has_pending
    if st.button("AI 맥락 제안 만들기", type="primary", disabled=not can_process, use_container_width=True):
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


def _chat_tab(subject: Path, provider_name: str) -> None:
    st.caption("답변은 현재 맥락만 근거로 합니다. 최종 개입 판단은 담당자가 원문과 대조해 결정하세요.")
    consent = st.checkbox(
        f"비식별화한 누적 맥락과 질문을 {provider_name} API로 전송하는 데 동의합니다.",
        key=f"chat_consent_{subject.name}_{provider_name}",
    )
    history_key = f"chat_{subject.name}_{provider_name}"
    messages = st.session_state.setdefault(history_key, [])
    for message in messages:
        with st.chat_message(message["role"]):
            st.markdown(message["content"])
    prompt = st.chat_input("현재 욕구, 개입 이력, 다음 개입방향을 질문하세요", disabled=not consent)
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
    st.subheader("저장 대기 중인 서류 초안")
    st.warning("아직 대상자 작성서류 폴더에 저장되지 않았습니다. 내용을 검토하고 필요한 부분을 직접 수정하세요.")
    st.caption(
        f"{proposal.get('서류제목', '')} · {proposal.get('제공자', '')}/{proposal.get('모델', '')} · "
        f"제안 {proposal.get('제안시각', '')}"
    )
    edit_tab, preview_tab = st.tabs(("직접 수정", "서류 미리보기"))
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
        if st.button("이번 초안 미저장", use_container_width=True):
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
        "추가 작성 요청 (선택)",
        height=110,
        placeholder="예: 당사자의 강점과 최근 변화가 잘 드러나게 작성",
    )
    consent = st.checkbox(
        f"비식별화한 승인 맥락과 서류 양식을 {provider_name} API로 전송하는 데 동의합니다.",
        key=f"document_consent_{subject.name}_{provider_name}",
    )
    has_pending = bool(st.session_state.get(_document_pending_key(subject)))
    if has_pending:
        st.info("먼저 아래 저장 대기 초안을 저장하거나 미저장해 주세요.")
    can_generate = consent and not has_pending and (document_type != "자유서류" or bool(custom_title.strip()))
    if st.button("AI 서류 초안 만들기", type="primary", disabled=not can_generate, use_container_width=True):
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
        name_col, download_col = st.columns((3, 1))
        with name_col:
            st.markdown(f"**{path.name}**")
            st.caption(datetime.fromtimestamp(path.stat().st_mtime).astimezone().strftime("%Y-%m-%d %H:%M"))
        with download_col:
            st.download_button(
                "내려받기",
                data=path.read_bytes(),
                file_name=path.name,
                mime="text/markdown",
                key=f"saved_document_download_{subject.name}_{index}",
                use_container_width=True,
            )


def main() -> None:
    st.set_page_config(page_title=APP_TITLE, page_icon="🗂️", layout="wide", initial_sidebar_state="expanded")
    _apply_style()
    st.markdown(
        '<div class="case-masthead"><div class="eyebrow">LOCAL CASE CONTEXT</div>'
        '<h1>사례 맥락 기록실</h1><p>흩어진 기록을 한 사람의 시간과 욕구, 개입 방향으로 이어 봅니다.</p></div>',
        unsafe_allow_html=True,
    )
    subject, provider_name = _select_subject()
    if subject is None:
        st.info("왼쪽 ‘새 대상자 만들기’를 열어 첫 대상자를 등록하세요.")
        return
    info = context_manager.load_subject_info(subject)
    st.caption(f"현재 대상자 · {info.get('대상자이름', subject.name)} / 사례번호 {info.get('사례관리번호', '확인 필요')}")
    material_tab, document_tab, chat_tab = st.tabs(("자료 추가 & 맥락", "서류 작성", "질의응답"))
    with material_tab:
        _materials_tab(subject, provider_name)
    with document_tab:
        _document_tab(subject, provider_name)
    with chat_tab:
        _chat_tab(subject, provider_name)


if __name__ == "__main__":
    main()
