# Tracer

DART 공시를 근거로 초안의 주장을 검증하는 프로그램이다.

- 시작할 때 `docs/decisions.md`를 읽는다. 결정이 바뀌거나 실험이 끝나면 그 문서를 갱신한다.
- 점수를 다시 재면 `eval/results/README.md`에 남긴다.
- `eval/labels/`의 confirm102, eval100, hold40은 마지막 채점용이다. 문장이나 틀린 문항을 보며 고치지 않는다.
- 커밋과 push는 whitefox가 직접 한다. 커밋 메시지와 화면 문구는 한국어로 쓴다.
- `.env`와 `data/`는 올리지 않고, 키 값은 출력하지 않는다.
- 로컬 모델이 꺼져 있을 때 OpenAI로 대신 보내지 않는다.
- `data/reports/`의 증권사 보고서와 거기서 나온 글은 GitHub에도 OpenAI에도 보내지 않는다. 기록에는 수만 적는다.

실행: `uv run tracer app` (화면은 8600번), `uv run tracer label` (라벨 화면은 8601번), `uv run python -m pytest` (시험)
품질 채점: `uv run python -m eval.quality` (답을 다시 만들고 점수표를 쓴다. `--gpt`를 붙이면 OpenAI 요금이 든다), `uv run tracer grade` (사람이 채점하는 화면은 8602번)
로컬 모델: `wsl -d tracer -- bash /mnt/d/tracer/scripts/serve_qwen.sh`
