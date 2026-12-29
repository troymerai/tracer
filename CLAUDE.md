# Tracer

DART 공시를 근거로 초안의 주장을 검증하는 프로그램이다.

- 시작할 때 `docs/decisions.md`를 읽는다. 결정이 바뀌거나 실험이 끝나면 그 문서를 갱신한다.
- 점수를 다시 재면 `eval/results/README.md`에 남긴다.
- `eval/labels/`의 confirm102, eval100, hold40은 마지막 채점용이다. 문장이나 틀린 문항을 보며 고치지 않는다.
- 커밋과 push는 whitefox가 직접 한다. 커밋 메시지와 화면 문구는 한국어로 쓴다.
- `.env`와 `data/`는 올리지 않고, 키 값은 출력하지 않는다.
- 로컬 모델이 꺼져 있을 때 OpenAI로 대신 보내지 않는다.

실행: `uv run tracer app` (화면은 8600번), `uv run tracer label` (라벨 화면은 8601번), `uv run python -m pytest` (시험)
로컬 모델: `wsl -d tracer -- bash /mnt/d/tracer/scripts/serve_qwen.sh`
