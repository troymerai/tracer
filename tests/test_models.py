"""모델 고르기. 로컬 서버는 이 PC에 띄운 가짜 서버로 시험한다."""

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import openai
import pytest

from tracer.config import ConfigError
from tracer.llm import models
from tracer.llm.client import MAX_LATE, SAMPLE_TEMPERATURE, THINK_TOKENS, LLMClient, LLMTimeout, LLMUnavailable, Reply
from tracer.llm.models import CHOICES, GATEWAY, choose, connect, offered
from tracer.llm.schemas import Judgement

SETTINGS = (
    "LLM_MODEL", "OPENAI_API_KEY", "OPENAI_BASE_URL", "LLM_EFFORT",
    "LOCAL_LLM_URL", "LOCAL_LLM_MODEL", "NOVA_API_KEY", "NOVA_BASE_URL",
)
ANSWER = {"label": "불충분", "evidence": [], "reason": "이유"}


@pytest.fixture(autouse=True)
def settings(monkeypatch, tmp_path):
    """이 PC의 .env와 환경 변수가 시험에 섞이지 않게 한다."""
    values = {}
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(models, "read_setting", lambda name, default="": values.get(name) or default)
    return values


@pytest.fixture
def server(settings):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def _send(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            requests.append((self.path, self.headers["Authorization"], None))
            model = {"id": "Qwen/Qwen3.5-9B", "object": "model", "created": 0, "owned_by": "x"}
            self._send({"object": "list", "data": [model]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, self.headers["Authorization"], body))
            message = {"role": "assistant", "content": json.dumps(ANSWER, ensure_ascii=False)}
            self._send({
                "id": "1", "object": "chat.completion", "created": 0, "model": body["model"],
                "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
            })

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    settings["LOCAL_LLM_URL"] = f"http://127.0.0.1:{httpd.server_port}/v1"
    yield requests
    httpd.shutdown()
    httpd.server_close()


def test_choice_comes_from_option_then_setting_then_default(settings):
    assert choose().name == "qwen3.5-9b"
    settings["LLM_MODEL"] = "GPT-6-Luna"
    assert choose().name == "gpt-6-luna"
    assert choose("qwen3.5-9b").name == "qwen3.5-9b"
    with pytest.raises(ConfigError, match="gpt-6-luna, qwen3.5-9b"):
        choose("gpt-9")


def test_local_model_is_called_by_number():
    """이름(localhost)으로 부르면 Windows에서 연결할 때마다 2초를 기다린다."""
    assert "//127.0.0.1:" in models.LOCAL_URL


def test_local_model_answers_and_never_sees_openai_key(settings, server):
    settings["OPENAI_API_KEY"] = "sk-secret"
    backend = connect(CHOICES["qwen3.5-9b"])
    client = LLMClient(backend)
    assert client.ask("judge_v3", "질문", Judgement).label == "불충분"
    assert client.usage.input_tokens == 7
    path, _, body = server[-1]
    assert path == "/v1/chat/completions"
    assert body["model"] == "Qwen/Qwen3.5-9B"
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["response_format"]["json_schema"]["strict"] is True
    assert not any("sk-secret" in auth for _, auth, _ in server)


def test_thinking_is_only_asked_of_the_local_model(settings, server):
    client = LLMClient(connect(CHOICES["qwen3.5-9b"]))
    client.ask("judge_v3", "질문", Judgement, think=True)
    client.ask("judge_v3", "질문", Judgement, sample=1)
    client.ask("judge_v3", "질문", Judgement)
    thought, varied, plain = (body for _, _, body in server[-3:])
    assert thought["chat_template_kwargs"] == {"enable_thinking": True}
    assert thought["thinking_token_budget"] == THINK_TOKENS
    assert (varied["seed"], varied["temperature"]) == (1, SAMPLE_TEMPERATURE)
    assert plain["temperature"] == 0 and "seed" not in plain


def test_local_server_off_is_an_error_not_a_switch(settings):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    settings["OPENAI_API_KEY"] = "sk-secret"
    settings["LOCAL_LLM_URL"] = f"http://127.0.0.1:{port}/v1"
    with pytest.raises(LLMUnavailable, match="연결할 수 없습니다"):
        connect(CHOICES["qwen3.5-9b"])


def test_local_server_with_another_model(settings, server):
    settings["LOCAL_LLM_MODEL"] = "other"
    with pytest.raises(LLMUnavailable, match="있는 모델: Qwen/Qwen3.5-9B"):
        connect(CHOICES["qwen3.5-9b"])


def test_local_address_must_be_this_pc(settings):
    settings["LOCAL_LLM_URL"] = "https://example.com/v1"
    with pytest.raises(ConfigError, match="localhost"):
        connect(CHOICES["qwen3.5-9b"])


def test_openai_needs_key_and_uses_fixed_address(settings, monkeypatch):
    with pytest.raises(ConfigError, match="OPENAI_API_KEY"):
        connect(CHOICES["gpt-6-luna"])
    monkeypatch.setenv("OPENAI_BASE_URL", "http://localhost:1/v1")
    settings["OPENAI_API_KEY"] = "sk-secret"
    backend = connect(CHOICES["gpt-6-luna"])
    assert str(backend._client.base_url) == "https://api.openai.com/v1/"


def test_wrong_openai_key_is_named_without_showing_it(settings, monkeypatch):
    settings["OPENAI_API_KEY"] = "sk-secret"
    backend = connect(CHOICES["gpt-6-luna"])

    def refuse(**asked):
        answer = httpx.Response(401, request=httpx.Request("POST", "https://api.openai.com/v1/"))
        raise openai.AuthenticationError("Incorrect API key provided: sk-secret", response=answer, body=None)

    monkeypatch.setattr(backend._client.chat.completions, "create", refuse)
    with pytest.raises(LLMUnavailable, match="OPENAI_API_KEY를 확인") as found:
        backend.complete("", "", "a", {})
    assert "sk-secret" not in str(found.value)


def test_gateway_is_offered_only_with_its_key(settings):
    assert [c.name for c in offered()] == ["gpt-6-luna", "qwen3.5-9b"]
    settings["NOVA_API_KEY"] = "nova-secret"
    assert offered()[-1].name == GATEWAY
    assert "마인드로직 게이트웨이" in CHOICES[GATEWAY].notice


def test_gateway_has_its_own_address_and_key(settings):
    settings["OPENAI_API_KEY"] = "sk-secret"
    settings["NOVA_BASE_URL"] = "https://gateway.example/v1"
    with pytest.raises(ConfigError, match="NOVA_API_KEY"):  # OpenAI 키를 대신 보내지 않는다
        connect(CHOICES[GATEWAY])
    settings["NOVA_API_KEY"] = "nova-secret"
    backend = connect(CHOICES[GATEWAY])
    assert (str(backend._client.base_url), backend.model) == ("https://gateway.example/v1/", "gpt-6-luna")
    assert backend._client.api_key == "nova-secret" and not backend.local
    settings["NOVA_BASE_URL"] = "http://gateway.example/v1"
    with pytest.raises(ConfigError, match="https"):
        connect(CHOICES[GATEWAY])


def test_wrong_gateway_key_and_empty_credit_are_named(settings, monkeypatch):
    settings |= {"NOVA_API_KEY": "nova-secret", "NOVA_BASE_URL": "https://gateway.example/v1"}
    backend = connect(CHOICES[GATEWAY])
    for kind, status, said in (
        (openai.AuthenticationError, 401, "NOVA_API_KEY를 확인"), (openai.APIStatusError, 402, "크레딧이 모자랍니다"),
    ):
        def refuse(kind=kind, status=status, **asked):
            answer = httpx.Response(status, request=httpx.Request("POST", "https://gateway.example/v1/"))
            raise kind("nova-secret", response=answer, body=None)

        monkeypatch.setattr(backend._client.chat.completions, "create", refuse)
        with pytest.raises(LLMUnavailable, match=said) as found:
            backend.complete("", "", "a", {})
        assert "nova-secret" not in str(found.value)


def test_saved_answers_are_separate_for_each_model(tmp_path):
    class Fake:
        def __init__(self, model):
            self.model = model
            self.calls = 0

        def complete(self, *args):
            self.calls += 1
            return Reply(json.dumps(ANSWER))

    first, second = Fake("gpt-6-luna"), Fake("Qwen/Qwen3.5-9B")
    for backend in (first, second, first):
        LLMClient(backend, cache_dir=tmp_path).ask("judge_v3", "질문", Judgement)
    assert (first.calls, second.calls) == (1, 1)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Qwen_Qwen3.5-9B", "gpt-6-luna"]


def test_one_late_answer_does_not_stop_the_others():
    class Slow:
        model, local, late = "느린 모델", True, True

        def complete(self, *args, **more):
            if self.late:
                raise LLMTimeout("모델의 답이 너무 늦어 멈춤")
            return Reply(json.dumps(ANSWER))

    backend = Slow()
    client = LLMClient(backend, max_calls=100)
    for i in range(MAX_LATE - 1):
        with pytest.raises(LLMTimeout):
            client.ask("judge_v3", f"질문 {i}", Judgement)
    backend.late = False
    client.ask("judge_v3", "답을 받는 질문", Judgement)
    backend.late = True
    for i in range(MAX_LATE - 1):  # 한 번이라도 답을 받으면 다시 센다
        with pytest.raises(LLMTimeout):
            client.ask("judge_v3", f"질문 {i}", Judgement)
    with pytest.raises(LLMUnavailable):
        client.ask("judge_v3", "마지막 질문", Judgement)
