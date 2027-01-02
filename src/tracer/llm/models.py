"""고를 수 있는 모델 목록. 명령줄과 나중에 만들 화면이 함께 쓴다."""

from dataclasses import dataclass
from urllib.parse import urlsplit

from tracer.config import ConfigError, read_setting
from tracer.llm.client import OpenAIBackend


@dataclass(frozen=True)
class ModelChoice:
    name: str  # --model과 LLM_MODEL에 적는 이름
    label: str
    local: bool
    goes_to: str = ""  # 초안과 질문이 전송되는 곳. 이 PC에서 돌면 빈 글
    price: str = ""  # 초안 10문장에 드는 값

    @property
    def notice(self) -> str:
        if self.local:
            return f"{self.label}: 초안이 이 PC 밖으로 나가지 않습니다"
        return f"{self.label}: 초안 문장과 관련 공시 일부가 {self.goes_to}로 전송됩니다"


CHOICES = {
    c.name: c
    for c in (
        ModelChoice("gpt-6-luna", "OpenAI gpt-6-luna", False, "OpenAI", "약 $0.005"),
        ModelChoice("qwen3.5-9b", "로컬 Qwen3.5-9B", local=True),
        ModelChoice(
            "gateway-gpt-6-luna", "학교 게이트웨이 gpt-6-luna", False, "마인드로직 게이트웨이를 거쳐 OpenAI", "약 5크레딧"
        ),
    )
}
DEFAULT = "qwen3.5-9b"
OPENAI_URL = "https://api.openai.com/v1"
# localhost라고 적으면 Windows는 IPv6 주소(::1)부터 두드리고, 거절을 확인하는 데 2초를 쓴다. 연결할 때마다 그렇다.
LOCAL_URL = "http://127.0.0.1:8000/v1"
LOCAL_MODEL = "Qwen/Qwen3.5-9B"
GATEWAY = "gateway-gpt-6-luna"  # 학교 계정이 있는 사람만 쓴다


def offered() -> list[ModelChoice]:
    """고를 수 있게 보여 줄 모델. 게이트웨이는 키를 넣은 사람에게만 보인다."""
    return [c for c in CHOICES.values() if c.name != GATEWAY or read_setting("NOVA_API_KEY")]


def choose(name: str = "") -> ModelChoice:
    name = name or read_setting("LLM_MODEL", DEFAULT)
    if name.lower() not in CHOICES:
        raise ConfigError(f"고를 수 없는 모델입니다: {name} (가능: {', '.join(c.name for c in offered())})")
    return CHOICES[name.lower()]


def connect(choice: ModelChoice, check: bool = True) -> OpenAIBackend:
    """고른 모델에만 연결한다. 안 되면 오류를 내고, 다른 모델로 바꾸지 않는다.

    check가 거짓이면 로컬 모델이 켜져 있는지 보지 않는다. 나중에 켜서 쓸 때 그렇게 한다.
    """
    if choice.local:
        url = read_setting("LOCAL_LLM_URL", LOCAL_URL)
        if urlsplit(url).hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ConfigError("LOCAL_LLM_URL은 이 PC의 주소(localhost)여야 합니다.")
        # 실제 키 대신 아무 글이나 넣는다. OpenAI 키는 이쪽으로 보내지 않는다.
        backend = OpenAIBackend(
            "local",
            read_setting("LOCAL_LLM_MODEL", LOCAL_MODEL),
            url,
            {
                "temperature": 0,
                "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
            },
            local=True,
        )
        if check:
            backend.check()
        return backend
    key_name, model, url = "OPENAI_API_KEY", choice.name, OPENAI_URL
    if choice.name == GATEWAY:
        key_name, model, url = "NOVA_API_KEY", "gpt-6-luna", read_setting("NOVA_BASE_URL")
        if urlsplit(url).scheme != "https":  # 키와 초안을 암호화하지 않고 보내지 않는다
            raise ConfigError(".env 파일의 NOVA_BASE_URL에 https로 시작하는 게이트웨이 주소를 넣어 주세요.")
    key = read_setting(key_name)
    if not key:
        raise ConfigError(f".env 파일에 {key_name}가 없습니다.")
    # 생각하는 데 쓴 토큰도 요금에 들어가서 낮게 시작한다.
    options = {"store": False, "reasoning_effort": read_setting("LLM_EFFORT", "low")}
    return OpenAIBackend(key, model, url, options, key_name=key_name)
