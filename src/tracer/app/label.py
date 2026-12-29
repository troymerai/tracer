"""라벨 검수 화면. uv run tracer label"""

import time

import streamlit as st
import streamlit.components.v1 as components

from tracer.app.labels import ITEMS, agreement, load_ai_draft, load_items
from tracer.app.views import Section, filing_path
from tracer.config import DATA_DIR
from tracer.pipeline.verdict import (
    AGREES,
    DIFFERENT,
    NO_EVIDENCE,
    OPINION,
    OPPOSITE,
    UNKNOWN,
)
from tracer.retrieval.search import Searcher, load_chunks
from tracer.store.repo import Repo

LABELER = "whitefox"
VERDICTS = [AGREES, DIFFERENT, OPPOSITE, NO_EVIDENCE, UNKNOWN, OPINION]
COMPANIES = {"259630": "엠플러스", "290670": "대보마그네틱"}


@st.cache_resource(show_spinner="공시를 불러오는 중입니다")
def searcher(stock_code: str, as_of: str) -> Searcher:
    repo = Repo(DATA_DIR / "tracer.db")
    try:
        return Searcher(load_chunks(repo, stock_code, as_of))
    finally:
        repo.close()


def place(repo: Repo, span_id: str) -> str:
    _, report, day, toc = repo.span_place(span_id)
    return f"{report}, {toc.split(' > ')[-1]} ({day[:4]}.{day[4:6]}.{day[6:]} 접수)"


def show_filing(span_id: str) -> None:
    """원문에서 그 구간이 든 부분을 펼치고 노랗게 칠한다."""
    try:
        section = Section(filing_path(DATA_DIR, span_id.partition("#")[0]), span_id)
    except LookupError:
        st.warning("원문에서 이 구간을 찾지 못했습니다.")
        return
    components.html(
        f"""<style>
        body {{ font: 14px/1.6 'Malgun Gothic', sans-serif; color: #222; background: #fff; }}
        table {{ border-collapse: collapse; margin: 8px 0; }}
        td, th {{ border: 1px solid #ccc; padding: 3px 6px; }}
        [id="{span_id}"], [id="{span_id}"] td {{ background: #fff3a3; }}
        </style>{section.body}
        <script>
        const found = document.getElementById("{span_id}");
        if (found) scrollTo(0, found.getBoundingClientRect().top - 8);
        </script>""",
        height=620,
        scrolling=True,
    )


def open_filing(span_id: str) -> None:
    st.session_state.opened = span_id


def toggle(item_id: str, span_id: str) -> None:
    picked = st.session_state.setdefault(f"evidence-{item_id}", [])
    if span_id in picked:
        picked.remove(span_id)
    else:
        picked.append(span_id)


def go(index: int) -> None:
    st.session_state.index = index
    st.session_state.pop("opened", None)


def answer_side(repo: Repo, item, saved: dict, index: int, total: int) -> None:
    mine = saved.get(item.id)
    st.caption(f"{index + 1} / {total}번, {COMPANIES.get(item.stock_code, item.stock_code)}")
    st.markdown(f"#### {item.sentence}")
    if mine is None:
        st.session_state.setdefault(f"start-{item.id}", time.monotonic())
        verdict = st.radio("판정", VERDICTS, index=None, key=f"first-{item.id}")
    else:
        draft = load_ai_draft(item.id, saved)
        with st.container(border=True):
            first = mine["first"] or "없음 (일괄 확정)"
            st.markdown(f"내 첫 답: **{first}**  \nAI 답: **{draft['verdict']}** "
                        f"(확신 {draft['confidence']})")
            st.write(draft["reason"])
            for span_id in draft["evidence"]:
                st.button(place(repo, span_id), key=f"ai-{item.id}-{span_id}",
                          on_click=open_filing, args=(span_id,))
        if mine["first"]:
            same = draft["verdict"] == mine["first"]
            st.write("두 답이 같습니다." if same else "두 답이 다릅니다. 원문을 보고 정해 주세요.")
        current = mine["verdict"] or mine["first"]
        verdict = st.radio("확정할 판정", VERDICTS, index=VERDICTS.index(current),
                           key=f"final-{item.id}")

    picked = st.session_state.setdefault(
        f"evidence-{item.id}", list(mine["evidence"]) if mine else []
    )
    st.markdown("**고른 근거**")
    if not picked:
        st.caption("오른쪽에서 찾아 고릅니다. 없어도 저장할 수 있습니다.")
    for span_id in list(picked):
        left, right = st.columns([5, 1])
        left.button(place(repo, span_id), key=f"mine-{item.id}-{span_id}",
                    on_click=open_filing, args=(span_id,))
        right.button("빼기", key=f"drop-{item.id}-{span_id}", on_click=toggle,
                     args=(item.id, span_id))
    memo = st.text_input("메모 (선택)", value=mine["memo"] if mine else "", key=f"memo-{item.id}")

    if mine is None:
        if st.button("저장하고 AI 답 보기", type="primary", disabled=verdict is None):
            seconds = time.monotonic() - st.session_state[f"start-{item.id}"]
            repo.save_first_label(item.id, LABELER, verdict, picked, round(seconds, 1), memo)
            st.rerun()
        return
    if mine["verdict"]:
        st.success(f"확정: {mine['verdict']}")
    if st.button("이대로 확정", type="primary"):
        repo.confirm_label(item.id, LABELER, verdict, picked, memo)
        if index + 1 < total:
            go(index + 1)
        st.rerun()


def browse(repo: Repo, item) -> None:
    """보고서를 골라 목차에서 바로 연다. 손익계산서처럼 글로 찾기 어려운 표에 쓴다."""
    reports = [
        (rcept_no, name)
        for rcept_no, kind, name, day, _ in reversed(repo.company_filings(item.stock_code))
        if day <= item.as_of
    ]
    rcept_no, _ = st.selectbox("보고서", reports, format_func=lambda r: r[1],
                               key=f"report-{item.id}")
    longest = {}
    for span_id, _, text, toc, _ in repo.blocks(rcept_no):
        if toc and len(text) > len(longest.get(toc, ("", ""))[1]):
            longest[toc] = (span_id, text)
    toc = st.selectbox("목차", list(longest), format_func=lambda t: t.split(" > ")[-1],
                       index=None, placeholder="볼 부분을 고르세요", key=f"toc-{item.id}-{rcept_no}")
    if toc:
        span_id = longest[toc][0]
        st.button("노란 표나 문단을 근거로 고르기", key=f"pick-toc-{item.id}", on_click=toggle,
                  args=(item.id, span_id),
                  disabled=span_id in st.session_state.get(f"evidence-{item.id}", []))
        show_filing(span_id)


def filing_side(repo: Repo, item) -> None:
    if opened := st.session_state.get("opened"):
        st.button("원문 닫기", on_click=lambda: st.session_state.pop("opened", None))
        show_filing(opened)
    find, look = st.tabs(["말로 찾기", "보고서에서 보기"])
    with find:
        search(item)
    with look:
        browse(repo, item)


def search(item) -> None:
    exact = st.toggle("글자 그대로 찾기", key="exact")
    query = st.text_input("공시에서 찾기", value=item.sentence, key=f"query-{item.id}")
    index = searcher(item.stock_code, item.as_of)
    if exact:
        found = [c for c in index.chunks if query.strip() and query.strip() in c.text][:20]
    else:
        found = index.search(query, 8)
    if not found:
        st.write("찾은 곳이 없습니다.")
    picked = st.session_state.get(f"evidence-{item.id}", [])
    for number, chunk in enumerate(found):
        with st.container(border=True):
            day = chunk.rcept_date
            st.caption(f"{chunk.report_name}, {chunk.toc.split(' > ')[-1]} "
                       f"({day[:4]}.{day[4:6]}.{day[6:]} 접수)"
                       + (f", 단위 {chunk.unit}" if chunk.unit else ""))
            st.text(chunk.text[:400])
            left, right = st.columns(2)
            left.button("원문 보기", key=f"open-{item.id}-{number}", on_click=open_filing,
                        args=(chunk.span_id,))
            right.button("근거에서 빼기" if chunk.span_id in picked else "근거로 고르기",
                         key=f"pick-{item.id}-{number}", on_click=toggle,
                         args=(item.id, chunk.span_id))


def main() -> None:
    st.set_page_config("라벨 검수", layout="wide")
    items = load_items()
    repo = Repo(DATA_DIR / "tracer.db")
    try:
        saved = repo.labels(LABELER)
        done = [bool(saved.get(i.id, {}).get("verdict")) for i in items]
        if "index" not in st.session_state:
            go(done.index(False) if False in done else 0)
        with st.sidebar:
            st.markdown(f"**확정 {sum(done)} / {len(items)}**")
            for i, item in enumerate(items):
                mark = "확정" if done[i] else "확정 전" if item.id in saved else ""
                st.button(f"{i + 1}번 {mark}", key=f"go-{i}", on_click=go, args=(i,),
                          type="primary" if i == st.session_state.index else "secondary",
                          width="stretch")
            with st.expander("라벨 기준"):
                st.markdown(ITEMS.with_name("criteria.md").read_text(encoding="utf-8"))
        if all(done):
            same, total = agreement(saved)
            st.success("모두 확정했습니다. " + (
                f"AI 답을 보기 전 판정이 AI와 같은 문항은 {total}개 중 {same}개입니다."
                if total else "가리고 푼 문항이 없어 AI와의 일치율은 재지 않았습니다."
            ))
        index = st.session_state.index
        left, right = st.columns([2, 3], gap="large")
        with left:
            answer_side(repo, items[index], saved, index, len(items))
        with right:
            filing_side(repo, items[index])
    finally:
        repo.close()


main()
