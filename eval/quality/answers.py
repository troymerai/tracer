"""점수를 매길 답을 만든다. 채팅 질문과 연습 문장을 로컬 모델로 돌려 답과 보여 준 출처를 남긴다."""

import json
import re
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eval.quality import code_score
from eval.score import evidence_rank, sentence_verdict
from tracer.app import views
from tracer.app.labels import SETS, load_items
from tracer.chat import answer as chat
from tracer.facts.calc import Calculator
from tracer.llm.client import LLMClient
from tracer.pipeline.verify import Verifier, show_chunk
from tracer.retrieval.search import Chunk, Searcher, load_chunks
from tracer.store.repo import Repo

QUESTIONS = Path(__file__).with_name("questions.json")
SENTENCE_SETS = ("practice30", "dev128", "dev139")
SOURCES = 3  # 채점관에게 보여 줄 출처 수
SOURCE_LENGTH = 1800
TOGETHER = 4


def load_questions() -> list[dict]:
    return json.loads(QUESTIONS.read_text(encoding="utf-8"))


def answer_all(llm: LLMClient, rerank: Callable, report: Callable[[str], None] = print) -> list[dict]:
    rows = []
    for (name, code, as_of), jobs in _by_company().items():
        repo = Repo(SETS[name].data_dir / "tracer.db")
        try:
            corp = repo.corp_code(code)
            calc = Calculator(repo, corp, as_of)
            searcher = Searcher(load_chunks(repo, code, as_of), rerank=rerank)
            chunks = defaultdict(list)  # 긴 문단과 표는 여러 조각으로 나뉘어 있다
            for chunk in searcher.chunks:
                chunks[chunk.span_id].append(chunk)
            company = chat.Company(repo.company_name(corp), repo.latest_period(code, as_of))

            def one(job, *, repo=repo, calc=calc, searcher=searcher, chunks=chunks, company=company):
                if "sentence" in job:
                    return _sentence(job, company.name, repo, Verifier(calc, searcher, llm), chunks)
                return _question(job, company, calc, searcher, chunks, llm)

            with ThreadPoolExecutor(TOGETHER) as pool:
                rows += pool.map(one, jobs)
        finally:
            repo.close()
        report(f"{len(rows)}개 답함")
    return sorted(rows, key=lambda row: row["id"])


def _by_company() -> dict[tuple, list[dict]]:
    jobs = defaultdict(list)
    for q in load_questions():
        jobs[q["set"], q["stock_code"], q["as_of"]].append(q)
    for name in SENTENCE_SETS:
        gold = {d["id"]: d for d in json.loads(SETS[name].ai_drafts.read_text(encoding="utf-8"))["labels"]}
        for item in load_items(SETS[name].items):
            jobs[name, item.stock_code, item.as_of].append({
                "id": item.id, "set": name, "sentence": item.sentence,
                "gold": gold[item.id]["verdict"], "evidence": gold[item.id]["evidence"],
            })
    return jobs


def _question(job: dict, company, calc, searcher: Searcher, chunks: dict, llm: LLMClient) -> dict:
    reply = chat.ask(job["question"], None, company, calc, searcher, llm)
    row = {
        "id": job["id"], "type": "채팅", "company": company.name, "ask": job["question"], "kind": job["kind"],
        "answer": " ".join(filter(None, [reply.text, reply.detail])), "text": reply.text,
        "passages": reply.passages, "unsure": reply.unsure,
        "evidence": list(reply.evidence),
        "sources": shown_sources(reply.evidence, chunks, f"{job['question']} {reply.text}"),
    }
    return row | {"code": code_score.question(job, row, chunks)}


def _sentence(job: dict, company: str, repo: Repo, verifier: Verifier, chunks: dict) -> dict:
    [result] = verifier.run(job["sentence"])
    if (result.problem or "").startswith("모델에 연결할 수 없음"):
        raise SystemExit(result.problem)
    seen = [views.claim_view(repo, c) for c in result.claims]
    evidence = list(dict.fromkeys(e for c in result.claims for e in c.evidence))
    row = {
        "id": job["id"], "type": "문장", "company": company, "ask": job["sentence"], "kind": "문장",
        "answer": "\n".join(_claim_text(v, len(seen) > 1) for v in seen) or result.problem or "",
        "got": sentence_verdict(result), "unsure": any(c.unsure for c in result.claims),
        "evidence": evidence,
        "sources": shown_sources(evidence, chunks, " ".join([job["sentence"], *(v["reason"] for v in seen)])),
        # 찾지 못했으면 0, 정답에 근거가 없는 문장이면 None
        "rank": evidence_rank(verifier, job["sentence"], job["evidence"]) or 0 if job["evidence"] else None,
    }
    return row | {"code": code_score.sentence(job, row, chunks)}


def _claim_text(view: dict, several: bool) -> str:
    quote = f'"{view["quote"]}" ' if several else ""
    said = [f"판정: {view['verdict']}.", f"{view['headline']}.", view["reason"], *view["notes"]]
    return quote + " ".join(s for s in said if s)


def shown_sources(span_ids, chunks: dict[str, list[Chunk]], about: str) -> list[dict]:
    """출처마다 답과 가장 많이 겹치는 조각."""
    words = set(re.findall(r"\d[\d,.]*\d|[가-힣A-Za-z]{2,}", about))
    found = [
        max(chunks[e], key=lambda c: sum(w in f"{c.lead} {c.text}" for w in words))
        for e in dict.fromkeys(span_ids) if e in chunks
    ]
    return [
        {"span": c.span_id, "place": c.place, "text": show_chunk(c, f"{about} 억 원")[:SOURCE_LENGTH]}
        for c in found[:SOURCES]
    ]
