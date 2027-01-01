"""화면이 하는 대로 서버에 부탁하고 시간을 잰다. 모델 서버의 계기판도 함께 읽는다."""

import json
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

MODEL_METRICS = "http://127.0.0.1:8000/metrics"
LOOK_EVERY = 0.05  # 화면은 0.6초마다 묻지만, 서버가 언제 끝냈는지 보려고 더 자주 묻는다
_open = build_opener(ProxyHandler({})).open

# 모델 서버가 요청마다 재 둔 시간
MODEL_TIMES = {
    "차례 기다림": "vllm:request_queue_time_seconds",
    "첫 글자까지": "vllm:time_to_first_token_seconds",
    "글 읽기": "vllm:request_prefill_time_seconds",
    "답 쓰기": "vllm:request_decode_time_seconds",
    "답을 마칠 때까지": "vllm:e2e_request_latency_seconds",
}
MODEL_COUNTS = {
    "읽은 토큰": "vllm:prompt_tokens_total",
    "쓴 토큰": "vllm:generation_tokens_total",
    "다시 쓴 토큰": "vllm:prefix_cache_hits_total",
    "밀려난 요청": "vllm:num_preemptions_total",
}


class Tracer:
    def __init__(self, port: int):
        self.url = f"http://127.0.0.1:{port}"

    def _ask(self, path: str, body: dict | None = None, method: str | None = None):
        data = json.dumps(body).encode() if body is not None else None
        request = Request(self.url + path, data, {"Content-Type": "application/json"}, method=method)
        with _open(request, timeout=600) as answer:
            return json.load(answer)

    def ready(self) -> bool:
        try:
            return "models" in self._ask("/api/start")
        except (URLError, OSError):
            return False

    def take(self) -> dict:
        return self._ask("/speed/take")

    def verdicts(self) -> list[dict]:
        """마지막으로 가져간 뒤에 대조한 문장마다의 판정."""
        return self._ask("/speed/verdicts")

    def times(self, text: str) -> dict:
        """대조를 누르기 전에 화면이 보여 주는 것. 글에서 찾은 회사와, 모델마다 걸릴 시간."""
        return self._ask("/api/drafts/company", {"text": text})

    def choose(self, stock_code: str, wait: float) -> None:
        """화면에서 회사를 고르고 wait초 뒤에 단추를 누르는 것처럼 한다. 예전 코드에는 미리 읽는 길이 없다."""
        try:
            self._ask(f"/api/companies/{stock_code}/open", {})
        except HTTPError:
            pass
        time.sleep(wait)

    def check(self, draft, model: str) -> dict:
        """초안 하나를 대조한다. 누른 때부터 첫 결과가 보일 때까지와 전부 끝날 때까지."""
        self.take()
        before = model_metrics()
        pressed = time.time()
        job = self._ask("/api/verifications", {
            "company": draft.stock_code, "as_of": f"{draft.as_of[:4]}-{draft.as_of[4:6]}-{draft.as_of[6:]}",
            "model": model, "text": draft.text,
        })["id"]
        first = half = None
        while True:
            state = self._ask(f"/api/jobs/{job}?seen=0")
            if state["error"]:
                raise SystemExit(f"{draft.name}: {state['error']}")
            if first is None and (state["result"] or state.get("part")):
                first = time.time() - pressed
            if first and half is None and state["done"] * 2 >= state["total"]:
                half = time.time() - pressed  # 문장의 절반이 화면에 보인 때
            if state["result"]:
                break
            time.sleep(LOOK_EVERY)
        done = time.time() - pressed
        self._ask(f"/api/jobs/{job}", method="DELETE")
        stages = self.take()
        return {
            "name": draft.name, "first": first, "half": half, "done": done, "calls": state["result"]["calls"],
            "stages": [(name, a - pressed, b - pressed) for name, a, b in stages["rows"]],
            "missing": stages["missing"], "model": difference(before, model_metrics()),
        }

    def fetch(self, stock_code: str) -> dict:
        """처음 보는 회사의 공시를 받는다. 화면에 적히는 단계마다 얼마나 걸렸는지도 센다."""
        pressed = last = time.time()
        steps: dict[str, float] = {}
        self._ask(f"/api/companies/{stock_code}/fetch", {})
        while True:
            state = self._ask("/api/fetch")
            now = time.time()
            steps[state["step"]] = steps.get(state["step"], 0) + now - last
            last = now
            if state["error"]:
                raise SystemExit(f"{stock_code}: {state['error']}")
            if not state["running"]:
                break
            time.sleep(LOOK_EVERY)
        return {"name": stock_code, "done": last - pressed, "steps": steps}

    def ask(self, question, model: str) -> dict:
        self.take()
        before = model_metrics()
        pressed = time.time()
        self._ask("/api/chat", {"company": question.stock_code, "model": model, "question": question.text})
        done = time.time() - pressed
        stages = self.take()
        return {
            "name": question.kind, "first": done, "done": done,
            "stages": [(name, a - pressed, b - pressed) for name, a, b in stages["rows"]],
            "model": difference(before, model_metrics()),
        }


_LINE = re.compile(r"^(vllm:\w+?)(_bucket|_sum|_count)?(?:\{(.*)\})? (\S+)$")


def model_metrics() -> dict:
    """모델 서버의 지금까지 합계. 시간은 칸마다 센 수라 p50과 p95는 어림값이다."""
    with _open(MODEL_METRICS, timeout=10) as answer:
        lines = answer.read().decode().split("\n")
    wanted = {**{v: k for k, v in MODEL_TIMES.items()}, **{v: k for k, v in MODEL_COUNTS.items()}}
    found: dict = {}
    for line in lines:
        match = _LINE.match(line)
        if not match or match[1] not in wanted:
            continue
        name = wanted[match[1]]
        if name in MODEL_COUNTS:
            found[name] = found.get(name, 0) + float(match[4])
        elif match[2] == "_bucket":
            edge = re.search(r'le="([^"]+)"', match[3])[1]
            found.setdefault(name, {})[edge] = float(match[4])
    return found


def difference(before: dict, after: dict) -> dict:
    return {
        k: {edge: n - before.get(k, {}).get(edge, 0) for edge, n in v.items()} if isinstance(v, dict)
        else v - before.get(k, 0)
        for k, v in after.items()
    }


def settings() -> dict:
    """모델 서버를 어떤 설정으로 켰는지."""
    with _open(MODEL_METRICS, timeout=10) as answer:
        line = next((x for x in answer.read().decode().split("\n") if x.startswith("vllm:cache_config_info")), "")
    info = dict(re.findall(r'(\w+)="([^"]*)"', line))
    keys = ("gpu_memory_utilization", "kv_cache_size_tokens", "enable_prefix_caching", "num_gpu_blocks", "block_size")
    return {k: info.get(k, "") for k in keys}
