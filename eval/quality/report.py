"""점수표를 쓴다. 증권사 보고서에서 나온 것은 수만 적고 글은 적지 않는다."""

from collections import Counter
from datetime import date
from pathlib import Path

from eval.quality import human, judge, spoil
from eval.quality.answers import SENTENCE_SETS
from eval.quality.spoil import KINDS
from tracer.pipeline.verdict import AGREES, DIFFERENT, NO_EVIDENCE, OPINION, OPPOSITE, OUT_OF_SCOPE, UNKNOWN

RESULT = Path(__file__).parents[1] / "results" / "quality.md"
VERDICTS = (AGREES, DIFFERENT, OPPOSITE, NO_EVIDENCE, UNKNOWN, OPINION, OUT_OF_SCOPE)
JUDGES = {"gpt": "GPT (gpt-6-luna)", "gemma": "Gemma 4 12B"}


def write(saved: dict) -> Path:
    rows = saved["answers"] or []
    lines = [
        "# 품질 점수표", "",
        f"{date.today():%Y-%m-%d}에 `uv run python -m eval.quality`로 쟀다. 답은 로컬 Qwen3.5-9B가 했다.",
        f"채팅 질문은 Claude가 공시를 보고 만들었고, 문장은 고치면서 본 연습 문장({', '.join(SENTENCE_SETS)})이라 처음 보는 글보다 점수가 높게 나올 수 있다.",
        "", *_code(rows), *_sources(rows),
    ]
    if saved["reports"]:
        lines += _reports(saved["reports"])
    graded = {name: saved[name] for name in JUDGES if saved[name]}
    if graded:
        now = {judge.mark(r) for r in spoil.with_spoiled(rows) if judge.can_judge(r)}
        fresh = {name: [g for g in items if g.get("of") in now] for name, items in graded.items()}
        old = [JUDGES[name] for name, items in fresh.items() if len(items) < len(now)]
        lines += _judges({name: items for name, items in fresh.items() if items}, rows, old)
        lines += _people({name: [g for g in items if g.get("of")] for name, items in graded.items()})
    lines += _wrong(rows)
    RESULT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return RESULT


def _part(count: int, total: int) -> str:
    if not total:
        return "없음"
    share = f"{count / total:.0%}"
    return f"{count}/{total} ({f'{count / total:.1%}' if share == '100%' and count < total else share})"


def _count(rows: list[dict], key: str) -> str:
    asked = [r for r in rows if key in r["code"]]
    return _part(sum(bool(r["code"][key]) for r in asked), len(asked))


def _code(rows: list[dict]) -> list[str]:
    kinds = {k: [r for r in rows if r["kind"] == k] for k in ("수치", "글", "없음", "문장")}
    numbers, texts, nothing, sentences = kinds.values()
    answered = [r for r in texts if not r["code"]["declined"]]
    table = [
        ("채팅, 숫자를 묻는 질문에 맞게 답함", _count(numbers, "right")),
        ("그중 숫자", _count(numbers, "number")),
        ("그중 기간", _count(numbers, "period")),
        ("그중 연결인지 별도인지 밝힘", _count(numbers, "basis")),
        ("채팅, 글로 답하는 질문에 맞게 답함", _count(texts, "right")),
        ("그중 틀린 답을 함", _part(sum(not r["code"]["right"] for r in answered), len(texts))),
        ("그중 답이 있는데 모른다고 함", _count(texts, "declined")),
        ("공시에 답이 없는 질문에 모른다고 함", _count(nothing, "right")),
        ("연습 문장의 판정이 맞음", _count(sentences, "right")),
        ('"확실하지 않음"을 붙인 답 가운데 틀린 것 (많을수록 표시가 쓸모 있음)', _missed(rows, True)),
        ("그 표시가 없는 답 가운데 틀린 것 (적을수록 좋음)", _missed(rows, False)),
    ]
    return ["## 코드가 채점한 것", "", "| 항목 | 점수 |", "|---|---|", *(f"| {a} | {b} |" for a, b in table), ""]


def _missed(rows: list[dict], unsure: bool) -> str:
    """모른다고 한 답은 빼고 센다."""
    told = [r for r in rows if bool(r.get("unsure")) == unsure and not r["code"].get("declined")]
    return _part(sum(not r["code"]["right"] for r in told), len(told))


def _sources(rows: list[dict]) -> list[str]:
    chats = [r for r in rows if r["type"] == "채팅" and "found" in r["code"]]
    texts = [r for r in chats if "loose" in r["code"]]
    right = [r for r in chats if r["code"]["right"]]
    ranked = [r for r in rows if r.get("rank") is not None]
    table = [
        ("보여 준 출처에 답의 내용이 있음 (채팅)", _count(chats, "content")),
        ("그중 정답을 달 때 본 자리와 같은 곳", _count(chats, "found")),
        ("답에 적은 숫자가 모두 출처에 있음 (채팅)", _part(sum(not r["code"]["loose"] for r in texts), len(texts))),
        ("답은 맞는데 보여 준 출처에는 그 내용이 없음 (적을수록 좋음)", _part(sum(not r["code"]["content"] for r in right), len(right))),
        ("정답을 달 때 본 자리를 보여 줌 (연습 문장)", _count([r for r in rows if r["type"] == "문장"], "found")),
    ]
    if ranked:
        table.append(("찾은 글 앞 10개 안에 필요한 공시가 있음 (연습 문장)", _part(sum(0 < r["rank"] <= 10 for r in ranked), len(ranked))))
    return ["## 출처", "", "| 항목 | 점수 |", "|---|---|", *(f"| {a} | {b} |" for a, b in table), ""]


def _reports(saved: dict) -> list[str]:
    made = Counter(saved["made"]["counts"])
    changed = saved["changed"]
    total = sum(r["changed"] for r in changed.values())
    caught = sum(r["after"].get("다름", 0) for r in changed.values())
    same = sum(r["before"].get("같음", 0) for r in changed.values())
    different = sum(r["before"].get("다름", 0) for r in changed.values())
    unsure = sum(r["before"].get("확실하지 않음", 0) for r in changed.values())
    table = [
        ("만든 보고서: 표의 맞는 칸을 맞다고 함", _part(made["표 같음 맞음"], made["표 같음"])),
        ("만든 보고서: 표의 틀린 칸을 잡음", _part(made["표 다름 맞음"], made["표 다름"])),
        ("만든 보고서: 맞는 문장을 맞다고 함", _part(made["맞는 문장 맞음"], made["맞는 문장"])),
        ("만든 보고서: 틀린 문장을 잡음", _part(made["틀린 문장 맞음"], made["틀린 문장"])),
        ("만든 보고서: 전망, 주가, 의견을 틀렸다고 하지 않음", _part(made["대조할 수 없는 문장 맞음"], made["대조할 수 없는 문장"])),
        (f"증권사 보고서 {len(changed)}개: 맞던 칸의 숫자를 바꿔 넣으면 잡음", _part(caught, total)),
        (f"증권사 보고서 {len(changed)}개: 지난 실적이 공시와 같다고 한 칸", _part(same, same + different + unsure)),
    ]
    said = Counter()
    for row in saved["said_wrong"].values():
        said.update(row)
    claims = sum(said[v] for v in VERDICTS)
    if claims:
        table += [
            ("증권사 보고서의 글: 틀렸다고 잘라 말한 것 (모두 주장 수로 셈)", _part(said["틀렸다고 함"], claims)),
            ("그중 정말 틀림", _part(said["틀렸다고 함: 틀림"], said["틀렸다고 함"])),
            ("증권사 보고서의 글: 모델이 답하지 못해 대조하지 못한 문장", _part(said["대조하지 못함"], said["문장"])),
            ('증권사 보고서의 글: 틀린 것 같지만 "확실하지 않음"으로 보여 준 것', _part(said["확실하지 않지만 틀렸다고 봄"], claims)),
        ]
    return ["## 보고서", "", "만든 보고서는 공시 값으로 만든 PDF 3개다. 틀린 숫자와 문장을 심어 두었다.", "",
            "| 항목 | 점수 |", "|---|---|", *(f"| {a} | {b} |" for a, b in table), ""]


def _judges(graded: dict, rows: list[dict], old: list[str]) -> list[str]:
    right = {r["id"]: r["code"]["right"] for r in rows}
    lines = ["## AI 채점관", "", "0, 1, 2점으로 매겼다. 숫자를 묻는 질문과 모른다고 한 답은 코드가 채점해서 뺐다.", "",
             "| 채점관 | 항목 | 2점 | 1점 | 0점 | 다시 물어도 같음 | 순서를 바꿔도 같음 |", "|---|---|---|---|---|---|---|"]
    for name, items in graded.items():
        plain = [s for g in items if not g["spoiled"] and (s := judge.scores(g))]
        steady = judge.steadiness(items)
        for key, title in judge.CRITERIA.items():
            told = Counter(s[key] for s in plain)
            again, turned = (_part(*steady.get(f"{kind} {title}", (0, 0))) for kind in ("다시 물음", "순서 바꿈"))
            lines.append(f"| {JUDGES[name]} | {title} | {_part(told[2], len(plain))} | {told[1]} | {told[0]} | {again} | {turned} |")
    lines += ["", "채점관이 틀린 답을 알아보는지 보려고 맞은 답을 일부러 망가뜨려 섞었다. 내려가야 할 항목의 점수가 2점 아래면 알아본 것이다.", "",
              "| 채점관 | " + " | ".join(KINDS) + " | 코드가 맞다고 한 답에 모두 2점 | 코드가 틀렸다고 한 답을 알아봄 |", "|---|" + "---|" * (len(KINDS) + 2)]
    for name, items in graded.items():
        cells = []
        for kind, key in KINDS.items():
            told = [s[key] for g in items if g["spoiled"] == kind and (s := judge.scores(g))]
            cells.append(_part(sum(t < 2 for t in told), len(told)))
        plain = [(right[g["id"]], min(s.values()) == 2) for g in items if g["id"] in right and (s := judge.scores(g))]
        cells.append(_part(plain.count((True, True)), sum(ok for ok, _ in plain)))
        cells.append(_part(plain.count((False, False)), sum(not ok for ok, _ in plain)))
        lines.append(f"| {JUDGES[name]} | " + " | ".join(cells) + " |")
    if old:
        lines += ["", f"답이나 채점 기준이 바뀐 뒤 아직 다시 채점하지 않은 답이 있어 그 점수는 뺐다: {', '.join(old)}"]
    failed = [f"{JUDGES[name]} {n}개" for name, items in graded.items() if (n := sum(not judge.scores(g) for g in items))]
    if failed:
        lines += ["", f"채점관이 근거를 출처에서 옮기지 못해 점수를 쓰지 않은 답: {', '.join(failed)}"]
    if len(graded) == 2:
        one, two = ({g["id"]: s for g in items if (s := judge.scores(g))} for items in graded.values())
        both = one.keys() & two.keys()
        same = [f"{title} {_part(sum(one[i][key] == two[i][key] for i in both), len(both))}" for key, title in judge.CRITERIA.items()]
        lines += ["", f"두 채점관이 같은 점수를 준 비율: {', '.join(same)}"]
    return [*lines, ""]


def _people(graded: dict) -> list[str]:
    lines = ["## 사람과 견주기", ""]
    found = {name: human.compare(items) for name, items in graded.items()}
    if not any(found.values()):
        return [*lines, "아직 사람이 채점하지 않았다. `uv run tracer grade`로 채점하고 `uv run python -m eval.quality --report`를 실행한다.", ""]
    lines += ["카파는 우연히 맞은 몫을 뺀 일치율이다. 0.6이 넘으면 쓸 만하고 0.8이 넘으면 아주 비슷하다고 본다.", "",
              "| 채점관 | 항목 | 똑같은 점수 | 카파 | 사람이 낮게 준 답에 채점관도 낮게 줌 |", "|---|---|---|---|---|"]
    for name, items in found.items():
        for title, got in items.items():
            shown = "잴 수 없음" if got["kappa"] is None else f"{got['kappa']:.2f}"
            lines.append(f"| {JUDGES[name]} | {title} | {_part(got['same'], got['total'])} | {shown} | {_part(got['low_too'], got['low'])} |")
    return [*lines, ""]


def _wrong(rows: list[dict]) -> list[str]:
    """고칠 때 볼 목록. 연습 문장은 eval.score가 따로 남겨서 여기에는 수만 적는다."""
    chats = [r for r in rows if r["type"] == "채팅" and not r["code"]["right"]]
    lines = ["## 틀린 채팅 답", ""]
    for r in chats:
        text = " ".join(r["text"].split())
        lines.append(f"- {r['id']} {r['company']}, {r['ask']}: {text[:120]}")
    return lines if chats else [*lines, "없음"]
