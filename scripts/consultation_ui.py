"""사례별 전사문 검토와 기간별 상담 비교 화면."""

from __future__ import annotations

import hashlib
from datetime import date, timedelta
from pathlib import Path

import streamlit as st

from scripts import consultation_tools as tools, llm_client, workflow_manager


def transcript_panel(prefix: str, provider_name: str) -> None:
    with st.expander("소리노트 전사문에서 발언 가져오기"):
        st.caption("소리노트에서 내보낸 파일이나 복사한 전사문을 사용하세요. 원본은 사례 폴더에 복사하지 않습니다.")
        upload = st.file_uploader("전사문 파일 · 2MB 이하", type=["txt", "md", "srt"], key=prefix + "file")
        if upload is not None:
            if upload.size > tools.MAX_BYTES:
                st.error("파일이 2MB를 넘습니다. 전사문 일부만 붙여 넣어 주세요.")
                return
            raw = upload.getvalue()
        else:
            raw = st.text_area("전사문 붙여넣기", placeholder="[00:12] 당사자: 다음 주에 다시 참여하고 싶어요.",
                               key=prefix + "paste", height=100).encode("utf-8")
        if not raw:
            return
        try:
            speeches = tools.parse_transcript(raw)
        except ValueError as exc:
            st.error(str(exc))
            return
        source_key = prefix + hashlib.sha256(raw).hexdigest()
        speakers = list(dict.fromkeys(s.speaker for s in speeches))
        speaker = st.selectbox("당사자 화자", [None, *speakers], key=source_key + "_who",
                               format_func=lambda s: "전체에서 직접 선택" if s is None else s or "화자 미지정")
        search = st.text_input("발언 검색", key=source_key + "_query", placeholder="요청이나 합의한 내용을 찾아보세요.")
        matches = [s for s in speeches if (speaker is None or speaker == s.speaker)
                   and search.strip().casefold() in s.text.casefold()]
        if not matches:
            st.info("검색 조건에 맞는 발언이 없습니다.")
            return
        page = 1
        if len(matches) > 100:
            page = st.selectbox("구간", range(1, (len(matches) - 1) // 100 + 2),
                                format_func=lambda i: f"{(i-1)*100+1}~{min(i*100, len(matches))}번째 발언")
        rows = matches[(page - 1) * 100:page * 100]
        group = hashlib.sha256(repr((speaker, search, page)).encode()).hexdigest()
        select_key = source_key + group
        st.caption(f"전체 {len(speeches)}개 중 {len(matches)}개가 조건에 맞습니다. 선택한 화자와 시각을 원음으로 확인하세요.")
        local = provider_name if provider_name in llm_client.LOCAL_MODELS else "ollama"
        if st.button("로컬 AI로 주요 발언 추천", key=prefix + "recommend",
                     help="이 구간을 이 PC의 Ollama에서 읽어 발언 번호만 제안합니다. 기존 선택은 유지됩니다."):
            try:
                with st.spinner("원문에서 요청과 변화를 찾는 중입니다…"):
                    picks = tools.suggest_quotes(rows, llm_client.get_provider(local))
                if picks:
                    st.session_state[select_key] = sorted(set(st.session_state.get(select_key, [])) | set(picks))
                    st.caption("추천한 발언에 체크했습니다. 불필요한 항목은 선택을 해제하세요.")
                else:
                    st.info("추천된 발언이 없습니다. 아래에서 직접 고르세요.")
            except (ValueError, llm_client.LLMError) as exc:
                st.warning(str(exc))
        indices = st.multiselect("가져올 발언", range(len(rows)), key=select_key,
                                 format_func=lambda i: f"{i+1}. {rows[i].quote()}", placeholder="발언을 여러 개 고를 수 있습니다.")
        if indices:
            st.text("\n".join(rows[i].quote() for i in sorted(indices)))
        if st.button("선택한 발언을 기록에 넣기", disabled=not indices, key=prefix + "insert"):
            key = prefix + "words"
            lines = st.session_state.get(key, "").strip().splitlines()
            for i in sorted(indices):
                quote = rows[i].quote()
                if quote not in lines:
                    lines.append(quote)
            st.session_state[key] = "\n".join(lines)
            st.session_state[prefix + "imported"] = True
            st.session_state[prefix + "checked"] = False
            st.success("당사자 주요 발언에 넣었습니다. 기존 입력은 유지했습니다. 확인 후 아래에서 저장하세요.")


def change_tab(subject: Path) -> None:
    records = workflow_manager.list_consultations(subject, newest_first=True)
    actions = workflow_manager.list_actions(subject)
    st.subheader("상담과 후속 행동")
    col1, col2 = st.columns(2)
    days = col1.selectbox("비교 기간", (30, 90, 180, 365), index=1, format_func=lambda n: f"{n}일",
                          key=f"period_{subject.name}")
    end = col2.date_input("기준일", value=date.today(), key=f"period_end_{subject.name}")
    if end is None:
        return
    report = tools.activity(records, actions, end, days)
    st.caption(f"이번 기간 {report['start']} ~ {end}  ·  직전 기간 {report['previous']} ~ {report['start'] - timedelta(days=1)}")
    for column, (name, total) in zip(st.columns(3), report["current"].items()):
        previous = report["prior"][name]
        column.metric(name, f"{total}건", f"{total-previous:+d}건", delta_color="off",
                      help=f"직전 {days}일 동안 {previous}건")
    if any(report["current"].values()):
        import pandas as pd

        table = pd.DataFrame(report["groups"]).set_index("기간")
        series = table.reset_index().melt("기간", var_name="항목", value_name="건수")
        st.vega_lite_chart(series, {
            "mark": "bar", "height": 195,
            "encoding": {
                "x": {"field": "기간", "type": "nominal", "sort": None, "title": None,
                      "axis": {"labelAngle": -35}},
                "xOffset": {"field": "항목"},
                "y": {"field": "건수", "type": "quantitative", "axis": {"tickMinStep": 1}},
                "color": {"field": "항목", "type": "nominal", "legend": {"orient": "top", "title": None},
                          "scale": {"domain": list(table.columns), "range": ["#27634f", "#437996", "#b46b25"]}},
                "tooltip": [{"field": f} for f in ("기간", "항목", "건수")],
            },
        }, use_container_width=True)
        with st.expander("기간별 수치 보기"):
            st.dataframe(table, width="stretch")
    else:
        st.info("이 기간에 기록된 활동이 없습니다. 기준일이나 기간을 바꿔 보세요.")
    st.caption("서비스 기록은 제공·연계 서비스를 적은 상담 건수입니다. 행동 완료는 완료일 기준입니다. 건수만으로 사례의 호전이나 악화를 판단할 수 없습니다.")
    st.divider()
    st.subheader("상담 두 건 비교")
    st.caption("기간과 관계없이 전체 상담에서 두 건을 고를 수 있습니다. 같은 내용은 접어 두고 달라진 항목부터 확인하세요.")
    if len(records) < 2:
        st.info("상담을 두 건 이상 저장하면 발언과 합의, 다음 행동을 나란히 볼 수 있습니다.")
        return
    by_id = {r["id"]: r for r in records}
    ids = list(by_id)

    def label(key: str) -> str:
        r = by_id[key]
        return f"{r['상담일시'][:16].replace('T', ' ')} · {r['방식']} · 제{len(ids)-ids.index(key)}회"

    left, right = st.columns(2)
    later = right.selectbox("이후 상담", ids[:-1], format_func=label, key=f"later_{subject.name}")
    older = left.selectbox("이전 상담", ids[ids.index(later)+1:], format_func=label, key=f"older_{subject.name}_{later}")
    a, b = by_id[older], by_id[later]
    show_all = st.checkbox("같은 항목도 표시", key=f"equal_{subject.name}")
    shown = 0
    for field in tools.COMPARISON_FIELDS:
        if a.get(field) == b.get(field) and not show_all:
            continue
        shown += 1
        with st.container(border=True):
            st.markdown(f"**{field}**")
            for col, rec in zip(st.columns(2), (a, b)):
                value = rec.get(field)
                col.caption(rec["상담일시"][:10])
                col.text((", ".join(value) if isinstance(value, list) else value) or "미기록")
    if not shown:
        st.info("비교한 항목의 내용이 모두 같습니다.")
    st.download_button("두 상담 비교표 저장 · TXT", tools.comparison_text(a, b).encode("utf-8-sig"),
                       file_name=f"상담비교_{a['상담일시'][:10]}_{b['상담일시'][:10]}.txt",
                       mime="text/plain", key=f"compare_download_{subject.name}", on_click="ignore")
    st.caption("비교표에는 두 상담의 원문이 들어갑니다. 기관에서 승인한 위치에만 보관하세요.")
