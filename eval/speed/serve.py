"""시간을 재는 자를 단 Tracer 서버. eval.speed가 따로 띄운다. 직접 부를 일은 없다.

    python serve.py 공시폴더 포트

어느 버전의 코드인지는 PYTHONPATH가 정한다.
"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import uvicorn  # noqa: E402
from timers import Timers  # noqa: E402


def main() -> None:
    data_dir, port = Path(sys.argv[1]), int(sys.argv[2])
    timers = Timers()
    missing = timers.install()

    from tracer.app import server

    if hasattr(server, "History"):  # 재는 초안이 사용자의 이전 기록에 섞이지 않게 한다. 예전 코드에는 기록이 없다
        history = server.History
        # 두 버전을 함께 띄울 수 있게 포트마다 따로 둔다
        server.History = lambda path: history(Path(tempfile.gettempdir()) / f"tracer-speed-history-{port}.db")
    said = _keep_verdicts(server.views)
    app = server.create_app(data_dir)
    app.router.routes.insert(0, _route(timers, missing))
    app.router.routes.insert(0, _said(said))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def _keep_verdicts(views) -> list[dict]:
    """화면에 보내는 문장마다 판정을 함께 적어 둔다. 화면은 자신 없는 판정을 "확인 필요"로 바꿔 보여 주기 때문이다."""
    said: list[dict] = []
    view = views.sentence_view

    def kept(repo, result):
        claims = [
            {"quote": c.quote, "verdict": c.verdict, "unsure": bool(c.unsure), "cause": c.cause, "found": c.found,
             "reason": c.reason, "evidence": list(c.evidence)}
            for c in result.claims
        ]
        said.append({"number": result.sentence.number, "text": result.sentence.text, "claims": claims,
                     "problem": result.problem})
        return view(repo, result)

    views.sentence_view = kept
    return said


def _said(said: list[dict]):
    from fastapi.routing import APIRoute

    def take() -> list[dict]:
        rows = sorted(said, key=lambda row: row["number"])
        said.clear()
        return rows

    return APIRoute("/speed/verdicts", take)


def _route(timers: Timers, missing: list[str]):
    from fastapi.routing import APIRoute

    def take() -> dict:
        return {"rows": timers.take(), "missing": missing}

    return APIRoute("/speed/take", take)


if __name__ == "__main__":
    main()
