"""답을 사람이 채점하는 화면. uv run tracer grade

AI 채점관이 매긴 점수를 믿어도 되는지 보려고, 같은 답을 사람이 먼저 채점한다. AI의 점수는 보여 주지 않는다.
"""

import json
import time
from pathlib import Path

import streamlit as st

from tracer.config import DATA_DIR
from tracer.dart_core.files import write_atomic

ITEMS = DATA_DIR / "quality" / "human_items.json"
SAVED = DATA_DIR / "quality" / "human.json"
# 항목마다 (물음, 2점, 1점, 0점)
CRITERIA = {
    "채팅": {
        "fit": ("물은 것에 답했나요?", "맞게 답함", "조금 어긋남", "다른 답을 함"),
        "complete": ("빠진 것이 없나요?", "다 답함", "일부 빠짐", "중요한 것이 빠짐"),
        "grounded": ("답의 내용이 오른쪽 출처에 있나요?", "모두 있음", "일부는 없음", "중요한 것이 없거나 다름"),
    },
    "문장": {
        "fit": ("설명이 이 문장이 말한 것을 다루나요?", "그 내용을 확인함", "조금 다른 것을 확인함", "다른 것을 확인함"),
        "complete": ("문장이 말한 것을 다 확인했나요?", "다 확인함", "일부를 지나침", "중요한 것을 지나침"),
        "grounded": ("판정과 설명이 오른쪽 출처와 맞나요?", "모두 맞음", "일부는 출처에 없음", "출처와 다름"),
    },
}


def load(path: Path, empty):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else empty


def go(index: int) -> None:
    st.session_state.index = index


def questions(item: dict, mine: dict | None) -> dict[str, int | None]:
    picked = {}
    for key, (ask, *choices) in CRITERIA[item["type"]].items():
        before = 2 - mine[key] if mine else None
        picked[key] = st.radio(ask, range(3), index=before, format_func=choices.__getitem__,
                               horizontal=True, key=f"{key}-{item['id']}")
    return picked


def main() -> None:
    st.set_page_config("Tracer 채점", layout="wide")
    items = load(ITEMS, [])
    if not items:
        st.info("채점할 답이 아직 없습니다. 먼저 uv run python -m eval.quality 를 실행하세요.")
        return
    saved = load(SAVED, {})
    left_over = [i for i, item in enumerate(items) if item["id"] not in saved]
    index = st.session_state.setdefault("index", left_over[0] if left_over else 0)
    item = items[index]
    st.session_state.setdefault(f"start-{item['id']}", time.monotonic())

    before, middle, after = st.columns([1, 6, 1])
    before.button("이전", disabled=index == 0, on_click=go, args=(index - 1,))
    after.button("다음", disabled=index == len(items) - 1, on_click=go, args=(index + 1,))
    middle.progress(len(saved) / len(items), f"{len(items)}개 중 {len(saved)}개 채점함, 지금 {index + 1}번째")
    if not left_over:
        middle.success("모두 채점했습니다. uv run python -m eval.quality --report 를 실행하면 AI 채점관과 얼마나 같은지 나옵니다.")

    left, right = st.columns([1, 1], gap="large")
    with left:
        about = "질문" if item["type"] == "채팅" else "초안에 있던 문장"
        st.caption(f"{item['company']}, {about}")
        st.markdown(f"#### {item['ask']}")
        st.caption("Tracer의 답" if item["type"] == "채팅" else "Tracer의 판정과 설명")
        with st.container(border=True):
            st.text(item["answer"])
        picked = questions(item, saved.get(item["id"]))
        memo = st.text_input("메모 (선택)", value=saved.get(item["id"], {}).get("memo", ""), key=f"memo-{item['id']}")
        if st.button("저장하고 다음", type="primary", disabled=None in picked.values()):
            seconds = round(time.monotonic() - st.session_state[f"start-{item['id']}"], 1)
            saved[item["id"]] = {k: 2 - v for k, v in picked.items()} | {"memo": memo, "seconds": seconds}
            write_atomic(SAVED, json.dumps(saved, ensure_ascii=False, indent=1).encode("utf-8"))
            rest = [i for i in left_over if i != index]
            go(next((i for i in rest if i > index), rest[0] if rest else index))
            st.rerun()
        st.caption("오른쪽 출처만 보고 채점하면 됩니다. 채점관이 틀린 답을 알아보는지 보려고 일부러 망가뜨린 답도 섞여 있습니다.")
    with right:
        for number, source in enumerate(item["sources"], 1):
            with st.container(border=True):
                st.caption(f"출처 {number}. {source['place']}")
                st.text(source["text"])


if __name__ == "__main__":
    main()
