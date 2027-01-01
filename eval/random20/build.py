"""data/random20/write에 손으로 쓴 문장을 확인하고 초안, 질문, 정답, 다시 풀 문제로 만든다. 모델은 부르지 않는다.

uv run python -m eval.random20.build            틀린 꼴이 있으면 적고 멈춘다. 없으면 모두 쓴다
"""

import json
import random
import re
import sqlite3
import sys
from contextlib import closing
from datetime import date

from eval.random20.draw import AS_OF, FOLDER, HERE, SEED
from eval.random20.freeze import FROZEN, GOLD
from eval.random20.sheet import ACCOUNTS, companies, unusable
from tracer.drafts.sentences import split_sentences

VERDICTS = {"일치": "공시와 일치", "숫자": "숫자가 다름", "반대": "공시와 반대", "근거없음": "공시에 근거 없음", "의견": "의견"}
KINDS = {"Q수치": "수치", "Q글": "글", "Q없음": "없음"}
BASIS = {"연결": "CFS", "별도": "OFS"}
CHECKED_BY_HUMAN = 30


def read(path) -> tuple[list[list[str]], dict[str, str]]:
    rows, skipped = [], {}
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split("|")
        if parts[0] == "skip":
            skipped[f"{parts[1]} {parts[2]}"] = parts[3]
        elif parts[0] == "Q글":
            want, _, avoid = "|".join(parts[4:]).rpartition("|")
            rows.append([*parts[:4], want, avoid])
        elif parts[0]:
            rows.append(parts)
    return rows, skipped


def values(db, code: str) -> dict[tuple, tuple[int, str]]:
    """(계정, 기간, 연결인지) -> (원, 공시). 같은 기간이면 가장 늦게 낸 값이다."""
    found = {}
    for account, value, start, end, basis, filing in db.execute(
        "SELECT account_code, value, start_date, end_date, fs_div, rcept_no FROM fact JOIN filing USING (rcept_no)"
        " WHERE stock_code = ? AND rcept_date <= ? AND withdrawn = 0 ORDER BY rcept_no", (code, AS_OF)):
        if value is not None and account in ACCOUNTS:
            period = f"{start[:7]}~{end[:7]}" if start else end[:7]
            found[ACCOUNTS[account], period, basis] = (value, filing)
    return found


def before(period: str) -> str:
    """증감률을 견줄 기간. 잔액은 앞 사업연도 말, 나머지는 한 해 전 같은 기간."""
    if "~" not in period:
        return f"{int(period[:4]) - 1}-12"
    return "~".join(f"{int(p[:4]) - 1}{p[4:]}" for p in period.split("~"))


def asked_value(found: dict, how: str, basis: str) -> tuple[float, list[str]]:
    way, account, period = how.split(":")
    value, filing = found[account, period, BASIS[basis]]
    if way == "amount":
        return value, [filing]
    other = ("매출액", period) if way == "ratio" else (account, before(period))
    base, base_filing = found[(*other, BASIS[basis])]
    return round((100 * value / base) if way == "ratio" else 100 * (value / base - 1), 4), [filing, base_filing]


def main() -> None:
    if FROZEN.exists():
        raise SystemExit("이미 고정했습니다.")
    slots = json.loads((HERE / "slots.json").read_text(encoding="utf-8"))
    wrong, drafts, asked, labels, record, blind, key = [], [], [], [], [], {}, {}
    with closing(sqlite3.connect(f"file:{(FOLDER / 'tracer.db').as_posix()}?mode=ro", uri=True)) as db:
        texts = lambda span: (db.execute("SELECT text FROM span WHERE span_id = ?", (span,)).fetchone() or [None])[0]  # noqa: E731
        for n, company in enumerate(companies(), 1):
            code = company["stock_code"]
            rows, skipped = read(FOLDER / "write" / f"{n:02}.txt")
            mine = {kind: [s for s in slots[kind] if s["stock_code"] == code] for kind in ("sentences", "questions")}
            written = {"sentences": [r for r in rows if r[0] in VERDICTS], "questions": [r for r in rows if r[0] in KINDS]}
            if [r for r in rows if r[0] not in VERDICTS | KINDS]:
                wrong.append(f"{n:02}: 모르는 줄")
            own = {r for (r,) in db.execute("SELECT rcept_no FROM filing WHERE stock_code = ?", (code,))}
            found = values(db, code)
            said = []
            for kind, slots_ in mine.items():
                if len(slots_) != len(written[kind]):
                    wrong.append(f"{n:02}: {kind} {len(written[kind])}개, 자리는 {len(slots_)}개")
                for slot, row in zip(slots_, written[kind]):
                    name, place = slot["id"], row[1] if kind == "questions" else row[2]
                    options = slot.get("money") or slot["spots"]
                    used = int(place[1:]) - 1
                    if (place[0] == "m") != ("money" in slot) or used >= len(options):
                        wrong.append(f"{name}: 자리 {place}")
                        continue
                    passed = []
                    for i in range(used):
                        why = skipped.get(f"{name} {place[0]}{i + 1}") or ("spots" in slot and unusable(texts(options[i]) or ""))
                        passed.append({"place": options[i], "why": why})
                        if not why:
                            wrong.append(f"{name}: {place[0]}{i + 1}을 건너뛴 까닭이 없음")
                    record.append({"id": name, "used": options[used], "skipped": passed})
                    if kind == "sentences":
                        verdict, sure, _, evidence, text, memo = row
                        if VERDICTS[verdict] != slot["goal"]:
                            wrong.append(f"{name}: {verdict}, 뽑힌 것은 {slot['goal']}")
                        said.append(text)
                        labels.append({"id": name, "verdict": slot["goal"], "confidence": sure, "evidence": [evidence], "reason": memo})
                    else:
                        question = {"id": name, "set": "random20", "stock_code": code, "as_of": AS_OF, "question": "", "kind": slot["kind"]}
                        if KINDS[row[0]] != slot["kind"]:
                            wrong.append(f"{name}: {row[0]}, 뽑힌 것은 {slot['kind']}")
                        if row[0] == "Q수치":
                            _, _, _, evidence, question["question"], how, unit, when, basis = row
                            value, filings = asked_value(found, how, basis)
                            question |= {"value": value, "unit": unit, "when": when, "basis": basis, "evidence": filings}
                            if evidence not in filings:
                                wrong.append(f"{name}: 값은 {filings}에 있음 ({evidence})")
                        elif row[0] == "Q글":
                            _, _, evidence, question["question"], want, avoid = row
                            question |= {"want": want.split(";;"), "evidence": [evidence]}
                            if avoid:
                                question["avoid"] = avoid
                            # 표의 칸에는 % 표시가 없어서 붙여 본다
                            shown = (texts(evidence) or "").replace(" |", "% |")
                            if miss := [w for w in question["want"] if not re.search(w, shown)]:
                                wrong.append(f"{name}: 근거에 없는 말 {miss}")
                        else:
                            _, _, evidence, question["question"] = row
                        asked.append(question)
                    if evidence.split("#")[0] not in own or "#" in evidence and texts(evidence) is None:
                        wrong.append(f"{name}: 없는 근거 {evidence}")
            ids = [s["id"] for s in mine["sentences"]]
            text = "\n\n".join(" ".join(said[i:i + 5]) for i in range(0, len(said), 5))
            if [s.text for s in split_sentences(text)] != said:
                wrong.append(f"{n:02}: 문장이 다르게 나뉨 {[s.text[:30] for s in split_sentences(text) if s.text not in said]}")
            drafts.append({"id": f"R{n:02}", "stock_code": code, "text": text, "sentences": ids})
            # 번호로 답이 없는 질문을 짐작하지 못하게 차례를 섞고 새 번호를 단다
            order = [q for q in asked if q["stock_code"] == code]
            random.Random(f"{SEED}-blind-{code}").shuffle(order)
            new = {f"Q{n:02}-{letter}": q for letter, q in zip("가나다", order)}
            key |= {k: q["id"] for k, q in new.items()}
            blind[n] = {
                "company": company["name"], "stock_code": code, "written_on": "2027-01-01", "draft": text,
                "sentences": [{"id": i, "text": t} for i, t in zip(ids, said)],
                "questions": [{"id": k, "question": q["question"]} for k, q in new.items()],
            }
    for line in wrong:
        print("!", line)
    if wrong:
        raise SystemExit(f"고칠 것 {len(wrong)}개")
    ids = [row["id"] for row in labels]
    picked = sorted(random.Random(f"{SEED}-check").sample(ids, CHECKED_BY_HUMAN))

    def save(path, what) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(what, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")

    save(HERE / "drafts.json", drafts)
    save(HERE / "questions.json", asked)
    save(HERE / "record.json", record)
    save(HERE / "check30.json", picked)
    save(GOLD, {"date": f"{date.today()}", "labels": labels})
    save(FOLDER / "blind_key.json", key)
    for n, what in blind.items():
        save(FOLDER / "blind" / f"{n:02}.json", what)
    print(f"초안 {len(drafts)}편, 문장 {len(labels)}개, 질문 {len(asked)}개")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
