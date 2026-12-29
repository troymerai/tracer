"""라벨 검수 화면. uv run tracer label"""

import time
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from tracer.app.labels import LABELS, SETS, agreement, load_ai_draft, load_items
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


@st.cache_resource(show_spinner="공시를 불러오는 중입니다", max_entries=4)
def searcher(data_dir: Path, stock_code: str, as_of: str) -> Searcher:
    repo = Repo(data_dir / "tracer.db")
    try:
        return Searcher(load_chunks(repo, stock_code, as_of))
    finally:
        repo.close()


def place(repo: Repo, span_id: str) -> str:
    _, report, day, toc = repo.span_place(span_id)
    return f"{report}, {toc.split(' > ')[-1]} ({day[:4]}.{day[4:6]}.{day[6:]} 접수)"


def show_filing(data_dir: Path, span_id: str) -> None:
    """원문에서 그 구간이 든 부분을 펼치고 노랗게 칠한다."""
    try:
        section = Section(filing_path(data_dir, span_id.partition("#")[0]), span_id)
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


def answer_side(repo: Repo, filings: Repo, item_set, item, saved: dict, following) -> None:
    """repo에는 답을 저장하고 filings에서는 공시를 읽는다. following은 확정한 뒤에 열 문항 번호."""
    mine = saved.get(item.id)
    st.caption(f"{item.id}, {company_name(item_set.data_dir, item.stock_code)}")
    st.markdown(f"#### {item.sentence}")
    if mine is None:
        st.session_state.setdefault(f"start-{item.id}", time.monotonic())
        verdict = st.radio("판정", VERDICTS, index=None, key=f"first-{item.id}")
    else:
        draft = load_ai_draft(item.id, saved, item_set.ai_drafts)
        with st.container(border=True):
            first = mine["first"] or "없음 (일괄 확정)"
            st.markdown(f"내 첫 답: **{first}**  \nAI 답: **{draft['verdict']}** "
                        f"(확신 {draft['confidence']})")
            st.write(draft["reason"])
            for span_id in draft["evidence"]:
                st.button(place(filings, span_id), key=f"ai-{item.id}-{span_id}",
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
        left.button(place(filings, span_id), key=f"mine-{item.id}-{span_id}",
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
        if following is not None:
            go(following)
        st.rerun()


def browse(filings: Repo, item_set, item) -> None:
    """보고서를 골라 목차에서 바로 연다. 손익계산서처럼 글로 찾기 어려운 표에 쓴다."""
    reports = [
        (rcept_no, name)
        for rcept_no, kind, name, day, _ in reversed(filings.company_filings(item.stock_code))
        if day <= item.as_of
    ]
    rcept_no, _ = st.selectbox("보고서", reports, format_func=lambda r: r[1],
                               key=f"report-{item.id}")
    longest = {}
    for span_id, _, text, toc, _ in filings.blocks(rcept_no):
        if toc and len(text) > len(longest.get(toc, ("", ""))[1]):
            longest[toc] = (span_id, text)
    toc = st.selectbox("목차", list(longest), format_func=lambda t: t.split(" > ")[-1],
                       index=None, placeholder="볼 부분을 고르세요", key=f"toc-{item.id}-{rcept_no}")
    if toc:
        span_id = longest[toc][0]
        st.button("노란 표나 문단을 근거로 고르기", key=f"pick-toc-{item.id}", on_click=toggle,
                  args=(item.id, span_id),
                  disabled=span_id in st.session_state.get(f"evidence-{item.id}", []))
        show_filing(item_set.data_dir, span_id)


def filing_side(filings: Repo, item_set, item) -> None:
    if opened := st.session_state.get("opened"):
        st.button("원문 닫기", on_click=lambda: st.session_state.pop("opened", None))
        show_filing(item_set.data_dir, opened)
    find, look = st.tabs(["말로 찾기", "보고서에서 보기"])
    with find:
        search(item_set, item)
    with look:
        browse(filings, item_set, item)


def search(item_set, item) -> None:
    exact = st.toggle("글자 그대로 찾기", key="exact")
    query = st.text_input("공시에서 찾기", value=item.sentence, key=f"query-{item.id}")
    index = searcher(item_set.data_dir, item.stock_code, item.as_of)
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


@st.cache_data
def company_name(data_dir: Path, stock_code: str) -> str:
    repo = Repo(data_dir / "tracer.db")
    try:
        row = repo.db.execute("SELECT name FROM company WHERE stock_code = ?", (stock_code,)).fetchone()
        return row[0] if row else stock_code
    finally:
        repo.close()


def item_list(items: list, saved: dict, done: list[bool], first: dict[str, str]) -> None:
    def buttons(numbers: list[int]) -> None:
        for i in numbers:
            mark = "확정" if done[i] else "확정 전" if items[i].id in saved else ""
            st.button(f"{items[i].id} {mark}", key=f"go-{items[i].id}", on_click=go, args=(i,),
                      type="primary" if i == st.session_state.index else "secondary",
                      width="stretch")

    wanted = [i for i, item in enumerate(items) if item.id in first]
    if not wanted:
        return buttons(list(range(len(items))))
    st.markdown(f"**먼저 볼 문항 {sum(done[i] for i in wanted)} / {len(wanted)}**")
    buttons(wanted)
    with st.expander("나머지 문항"):
        buttons([i for i in range(len(items)) if i not in wanted])


def main() -> None:
    st.set_page_config("라벨 검수", layout="wide")
    with st.sidebar:
        ready = [name for name in reversed(SETS) if SETS[name].items.exists()]
        chosen = st.selectbox("문항 묶음", ready, format_func=lambda name: SETS[name].title)
    if st.session_state.get("set") != chosen:
        st.session_state.set = chosen
        st.session_state.pop("index", None)
        st.session_state.pop("opened", None)
    item_set = SETS[chosen]
    items = load_items(item_set.items)
    first = item_set.must_see()
    repo = Repo(DATA_DIR / "tracer.db")
    filings = Repo(item_set.data_dir / "tracer.db")
    try:
        ids = {i.id for i in items}
        saved = {k: v for k, v in repo.labels(LABELER).items() if k in ids}
        done = [bool(saved.get(i.id, {}).get("verdict")) for i in items]
        order = sorted(range(len(items)), key=lambda i: (items[i].id not in first, i))
        left_over = [i for i in order if not done[i]]
        if "index" not in st.session_state:
            go(left_over[0] if left_over else 0)
        index = st.session_state.index
        with st.sidebar:
            st.markdown(f"**확정 {sum(done)} / {len(items)}**")
            item_list(items, saved, done, first)
            with st.expander("라벨 기준"):
                st.markdown((LABELS / "criteria.md").read_text(encoding="utf-8"))
        if all(done):
            same, total = agreement(saved, item_set.ai_drafts)
            st.success("모두 확정했습니다. " + (
                f"AI 답을 보기 전 판정이 AI와 같은 문항은 {total}개 중 {same}개입니다."
                if total else "가리고 푼 문항이 없어 AI와의 일치율은 재지 않았습니다."
            ))
        following = next((i for i in left_over if i != index), None)
        left, right = st.columns([2, 3], gap="large")
        with left:
            answer_side(repo, filings, item_set, items[index], saved, following)
        with right:
            filing_side(filings, item_set, items[index])
    finally:
        repo.close()
        filings.close()


main()
