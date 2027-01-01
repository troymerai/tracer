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
        server.History = lambda path: history(Path(tempfile.gettempdir()) / "tracer-speed-history.db")
    app = server.create_app(data_dir)
    app.router.routes.insert(0, _route(timers, missing))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def _route(timers: Timers, missing: list[str]):
    from fastapi.routing import APIRoute

    def take() -> dict:
        return {"rows": timers.take(), "missing": missing}

    return APIRoute("/speed/take", take)


if __name__ == "__main__":
    main()
