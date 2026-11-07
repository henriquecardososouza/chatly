import base64
import json
import threading

import httpx
import pytest

from bot.bot_client import BotClient
from bot.history import History
from bot.llm import (
    FILE_INSTRUCTIONS,
    Attachment,
    MAX_RAW_ANSWER_CHARS,
    Delayed,
    GeminiLLM,
    LLMError,
    OllamaLLM,
    OpenAICompatLLM,
    StubLLM,
    build_llm,
)
from common.config import Config
from common.protocol import MsgType
from server.core import ChatServer

from conftest import Peer, wait_for

PROMPT = "Responda sempre em português do Brasil."


def ollama_reply(text: str) -> httpx.Response:
    return httpx.Response(200, json={"message": {"role": "assistant", "content": text}})


class FakeOllama:
    """httpx.MockTransport handler that records requests and answers from a script."""

    def __init__(self, *responses) -> None:
        self.requests: list[dict] = []
        self._responses = list(responses)
        self._lock = threading.Lock()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        with self._lock:
            self.requests.append(json.loads(request.content))
            item = self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]
        if isinstance(item, Exception):
            raise item
        return item(request) if callable(item) else item


def make_llm(fake: FakeOllama, timeout: float = 5.0) -> OllamaLLM:
    client = httpx.Client(transport=httpx.MockTransport(fake))
    return OllamaLLM("http://ollama.test:11434/", "llama3.2:3b", PROMPT, timeout, client=client)


def test_request_has_system_prompt_model_and_no_streaming():
    fake = FakeOllama(ollama_reply("Olá!"))
    assert make_llm(fake).ask("alice", "oi") == "Olá!"
    sent = fake.requests[0]
    assert sent["model"] == "llama3.2:3b"
    assert sent["stream"] is False
    system, user = sent["messages"]
    assert system["role"] == "system" and system["content"].startswith(PROMPT)
    assert FILE_INSTRUCTIONS in system["content"]
    assert user == {"role": "user", "content": "oi"}


def test_follow_up_carries_previous_turns():
    fake = FakeOllama(ollama_reply("TCP é confiável."), ollama_reply("Sim, por causa das retransmissões."))
    llm = make_llm(fake)
    llm.ask("alice", "o que é TCP?")
    llm.ask("alice", "por quê?")
    roles = [m["role"] for m in fake.requests[1]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]
    assert fake.requests[1]["messages"][1]["content"] == "o que é TCP?"


def test_other_users_do_not_see_the_context():
    fake = FakeOllama(ollama_reply("ok"))
    llm = make_llm(fake)
    llm.ask("alice", "pergunta privada da alice")
    llm.ask("bob", "outra coisa")
    assert all("alice" not in m["content"] for m in fake.requests[1]["messages"])


def test_context_is_limited_to_three_pairs():
    fake = FakeOllama(ollama_reply("ok"))
    llm = make_llm(fake)
    for i in range(6):
        llm.ask("alice", f"q{i}")
    # system + 6 remembered messages + the new question
    assert len(fake.requests[5]["messages"]) == 1 + 6 + 1
    assert fake.requests[5]["messages"][1]["content"] == "q2"


@pytest.mark.parametrize(
    "failure, expected",
    [
        (httpx.ConnectError("refused"), "conectar"),
        (httpx.ReadTimeout("slow"), "não respondeu em 5 s"),
        (httpx.ConnectTimeout("slow"), "não respondeu em 5 s"),
        (httpx.ReadError("reset"), "rede"),
        (httpx.Response(500, text="oops"), "HTTP 500"),
        (httpx.Response(404, json={"error": "model not found"}), "ollama pull llama3.2:3b"),
        (httpx.Response(200, text="not json"), "inválida"),
        (httpx.Response(200, json={"unexpected": True}), "inválida"),
        (ollama_reply("   "), "vazia"),
    ],
)
def test_failures_become_short_portuguese_llm_errors(failure, expected):
    llm = make_llm(FakeOllama(failure))
    with pytest.raises(LLMError, match=expected):
        llm.ask("alice", "oi")


def test_failed_turn_is_not_remembered():
    fake = FakeOllama(httpx.ConnectError("down"), ollama_reply("voltei"), ollama_reply("ok"))
    llm = make_llm(fake)
    with pytest.raises(LLMError):
        llm.ask("alice", "pergunta que falhou")
    llm.ask("alice", "segunda")
    llm.ask("alice", "terceira")
    assert all("falhou" not in m["content"] for m in fake.requests[2]["messages"])


def test_absurdly_large_raw_answers_are_truncated():
    llm = make_llm(FakeOllama(ollama_reply("x" * (MAX_RAW_ANSWER_CHARS + 500))))
    answer = llm.ask("alice", "oi")
    assert len(answer) == MAX_RAW_ANSWER_CHARS
    assert answer.endswith("…")


def test_shared_history_object_is_used():
    history = History()
    client = httpx.Client(transport=httpx.MockTransport(FakeOllama(ollama_reply("ok"))))
    llm = OllamaLLM("http://x", "m", PROMPT, 5, history=history, client=client)
    llm.ask("alice", "q")
    assert history.snapshot("alice")[0]["content"] == "q"


def test_openai_compatible_backend_sends_key_and_parses_choices():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers["authorization"]
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"choices": [{"message": {"content": "resposta da API"}}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    llm = OpenAICompatLLM("https://api.test/v1/", "modelo", PROMPT, 5, "chave-de-teste", client=client)
    assert llm.ask("alice", "oi") == "resposta da API"
    assert seen == {"auth": "Bearer chave-de-teste", "url": "https://api.test/v1/chat/completions"}


@pytest.mark.parametrize("status, expected", [(401, "chave"), (429, "Limite")])
def test_openai_compatible_backend_error_messages(status, expected):
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status)))
    llm = OpenAICompatLLM("https://api.test/v1", "m", PROMPT, 5, "k", client=client)
    with pytest.raises(LLMError, match=expected):
        llm.ask("alice", "oi")


GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta"


def gemini_reply(*texts: str, **extra) -> httpx.Response:
    parts = [{"text": text} for text in texts]
    return httpx.Response(200, json={"candidates": [{"content": {"role": "model", "parts": parts}}], **extra})


def make_gemini(handler, timeout: float = 5.0) -> GeminiLLM:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return GeminiLLM(GEMINI_URL + "/", "gemini-flash-latest", PROMPT, timeout, "chave-gemini", client=client)


def test_gemini_request_matches_the_generate_content_format():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("x-goog-api-key"), json.loads(request.content)))
        return gemini_reply("Olá!")

    assert make_gemini(handler).ask("alice", "oi") == "Olá!"
    url, key_header, body = seen[0]
    assert url == f"{GEMINI_URL}/models/gemini-flash-latest:generateContent"
    assert key_header == "chave-gemini"
    assert "chave-gemini" not in url
    (system_part,) = body["systemInstruction"]["parts"]
    assert system_part["text"].startswith(PROMPT) and FILE_INSTRUCTIONS in system_part["text"]
    assert body["contents"] == [{"role": "user", "parts": [{"text": "oi"}]}]


def test_gemini_history_uses_the_model_role_for_assistant_turns():
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return gemini_reply("resposta")

    llm = make_gemini(handler)
    llm.ask("alice", "primeira")
    llm.ask("alice", "segunda")
    roles = [content["role"] for content in bodies[1]["contents"]]
    assert roles == ["user", "model", "user"]
    assert all(content["role"] != "system" for content in bodies[1]["contents"])


def test_gemini_joins_text_parts_and_skips_thoughts():
    def handler(request: httpx.Request) -> httpx.Response:
        parts = [{"text": "pensando…", "thought": True}, {"text": "Parte 1. "}, {"text": "Parte 2."}]
        return httpx.Response(200, json={"candidates": [{"content": {"parts": parts}}]})

    assert make_gemini(handler).ask("alice", "oi") == "Parte 1. Parte 2."


@pytest.mark.parametrize(
    "response, expected",
    [
        (httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}}), "bloqueou a pergunta"),
        (httpx.Response(200, json={"candidates": [{"finishReason": "SAFETY"}]}), "política de segurança"),
        (httpx.Response(200, json={"candidates": []}), "inválida"),
        (httpx.Response(200, json=["não é objeto"]), "inválida"),
        (httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "  "}]}}]}), "vazia"),
        (httpx.Response(400, json={"error": {"message": "API key not valid. Please pass a valid API key."}}), "recusou a chave"),
        (httpx.Response(403, json={"error": {"message": "denied"}}), "negou o acesso"),
        (httpx.Response(404, json={"error": {"message": "gone"}}), "gemini-flash-latest"),
        (httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED"}}), "Limite de uso"),
        (httpx.Response(503, json={"error": {"status": "UNAVAILABLE"}}), "sobrecarregado"),
        (httpx.Response(400, text="não é json"), "HTTP 400"),
    ],
)
def test_gemini_failures_become_short_portuguese_llm_errors(response, expected):
    llm = make_gemini(lambda request: response)
    with pytest.raises(LLMError, match=expected):
        llm.ask("alice", "oi")


def test_gemini_failed_turn_is_not_remembered():
    bodies = []
    replies = [httpx.Response(503), gemini_reply("ok"), gemini_reply("ok")]

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return replies[len(bodies) - 1]

    llm = make_gemini(handler)
    with pytest.raises(LLMError):
        llm.ask("alice", "pergunta que falhou")
    llm.ask("alice", "segunda")
    llm.ask("alice", "terceira")
    assert "falhou" not in json.dumps(bodies[2], ensure_ascii=False)


def test_build_llm_gemini_requires_a_key_and_https(monkeypatch):
    cfg = Config()
    cfg.bot.backend = "gemini"
    cfg.bot.url = GEMINI_URL
    cfg.bot.model = "gemini-flash-latest"
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    with pytest.raises(LLMError, match="LLM_API_KEY"):
        build_llm(cfg)
    monkeypatch.setenv("LLM_API_KEY", "k")
    assert isinstance(build_llm(cfg), GeminiLLM)
    cfg.bot.url = "http://generativelanguage.googleapis.com/v1beta"
    with pytest.raises(LLMError, match="https"):
        build_llm(cfg)


def test_context_goes_into_the_system_prompt_and_not_into_the_history():
    fake = FakeOllama(ollama_reply("ok"))
    llm = make_llm(fake)
    llm.ask("alice", "resuma", context="Contexto: [14:00] bob: oi")
    llm.ask("alice", "e agora?", context="Contexto: [14:05] bob: tchau")
    first, second = (req["messages"] for req in fake.requests)
    assert "[14:00] bob: oi" in first[0]["content"]
    assert "[14:05] bob: tchau" in second[0]["content"] and "[14:00]" not in json.dumps(second[1:])


def test_quote_is_prepended_to_the_question():
    fake = FakeOllama(ollama_reply("ok"))
    make_llm(fake).ask("alice", "isso é viável?", quote=("bob", "o prazo é sexta"))
    sent = fake.requests[0]["messages"][-1]["content"]
    assert sent.startswith("(O usuário está respondendo a esta mensagem de bob: «o prazo é sexta»)")
    assert sent.endswith("isso é viável?")


def test_text_attachments_are_inlined_and_history_keeps_only_a_note():
    fake = FakeOllama(ollama_reply("li"))
    llm = make_llm(fake)
    note = Attachment("notas.md", "text/markdown", "# Título secreto\nconteúdo".encode())
    llm.ask("alice", "resuma", attachments=(note,))
    llm.ask("alice", "e agora?")
    sent = fake.requests[0]["messages"][-1]["content"]
    assert "[Arquivo anexado: notas.md]" in sent and "# Título secreto" in sent
    remembered = json.dumps(fake.requests[1]["messages"], ensure_ascii=False)
    assert "[anexo: notas.md]" in remembered and "Título secreto" not in remembered


def test_an_attachment_without_a_question_gets_a_default_instruction():
    fake = FakeOllama(ollama_reply("ok"))
    make_llm(fake).ask("alice", "  ", attachments=(Attachment("a.txt", "text/plain", b"x"),))
    assert "Analise o(s) arquivo(s) anexado(s)" in fake.requests[0]["messages"][-1]["content"]


def test_text_detection_uses_mime_or_extension():
    assert Attachment("x.bin", "text/plain", b"").is_text
    assert Attachment("x.json", "application/json", b"").is_text
    assert Attachment("codigo.PY", "application/octet-stream", b"").is_text
    assert not Attachment("foto.png", "image/png", b"").is_text
    assert not Attachment("a.pdf", "application/pdf", b"").is_text


def test_ollama_and_openai_style_backends_reject_non_text_attachments():
    pdf = Attachment("a.pdf", "application/pdf", b"%PDF")
    with pytest.raises(LLMError, match="a.pdf"):
        make_llm(FakeOllama(ollama_reply("x"))).ask("alice", "oi", attachments=(pdf,))
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    with pytest.raises(LLMError, match="a.pdf"):
        OpenAICompatLLM("https://api.test/v1", "m", PROMPT, 5, "k", client=client).ask("alice", "oi", attachments=(pdf,))


def test_generated_files_are_not_kept_in_history_only_their_names():
    answer = 'Segue.\n<arquivo nome="ata.pdf">\n# ' + "conteúdo enorme " * 200 + "\n</arquivo>"
    fake = FakeOllama(ollama_reply(answer), ollama_reply("ok"))
    llm = make_llm(fake)
    assert "<arquivo" in llm.ask("alice", "gere a ata")  # the caller still gets the whole answer
    llm.ask("alice", "e então?")
    remembered = json.dumps(fake.requests[1]["messages"], ensure_ascii=False)
    assert "[arquivo gerado: ata.pdf]" in remembered and "conteúdo enorme" not in remembered


def test_gemini_sends_pdfs_and_images_as_inline_data():
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return gemini_reply("li os arquivos")

    pdf = Attachment("ata.pdf", "application/pdf", b"%PDF-1.4 fake")
    image = Attachment("foto.png", "image/png", b"\x89PNG fake")
    make_gemini(handler).ask("alice", "descreva", attachments=(pdf, image))
    parts = bodies[0]["contents"][-1]["parts"]
    assert parts[0]["text"].endswith("descreva")
    assert parts[1]["inline_data"] == {"mime_type": "application/pdf", "data": base64.b64encode(pdf.data).decode()}
    assert parts[2]["inline_data"]["mime_type"] == "image/png"


def test_gemini_text_attachments_stay_in_the_prompt_and_are_not_sent_as_files():
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return gemini_reply("ok")

    make_gemini(handler).ask("alice", "resuma", attachments=(Attachment("a.csv", "text/csv", b"a,b\n1,2"),))
    (part,) = bodies[0]["contents"][-1]["parts"]
    assert "a,b\n1,2" in part["text"]


def test_gemini_refuses_unsupported_or_oversized_attachments_before_calling_the_api():
    called = []
    llm = make_gemini(lambda request: called.append(1) or gemini_reply("x"))
    with pytest.raises(LLMError, match="não aceita arquivos do tipo"):
        llm.ask("alice", "oi", attachments=(Attachment("a.docx", "application/vnd.openxmlformats", b"zip"),))
    with pytest.raises(LLMError, match="grandes demais"):
        llm.ask("alice", "oi", attachments=(Attachment("v.mp4", "video/mp4", bytes(15 * 1024 * 1024)),))
    assert called == []


def test_default_system_prompt_is_a_general_assistant_without_an_area_preamble():
    prompt = Config().bot.system_prompt
    assert "Sistemas Distribuídos" not in prompt and "português do Brasil" in prompt
    assert "não se apresente" in prompt


def test_ollama_cloud_sends_the_bearer_key_and_local_does_not():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization"))
        return ollama_reply("ok")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    OllamaLLM("https://ollama.com", "gemma4:31b", PROMPT, 5, api_key="segredo", client=client).ask("alice", "oi")
    OllamaLLM("http://127.0.0.1:11434", "llama3.2:3b", PROMPT, 5, client=client).ask("alice", "oi")
    assert seen == ["Bearer segredo", None]


@pytest.mark.parametrize(
    "status, expected",
    [(402, "créditos ou assinatura"), (401, "recusou a chave"), (404, "/api/tags")],
)
def test_ollama_cloud_error_messages(status, expected):
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status)))
    llm = OllamaLLM("https://ollama.com", "m", PROMPT, 5, api_key="k", client=client)
    with pytest.raises(LLMError, match=expected):
        llm.ask("alice", "oi")


def test_key_is_only_sent_over_tls_or_to_this_machine(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "segredo")
    cfg = Config()
    cfg.bot.backend = "ollama"
    cfg.bot.url = "http://servidor-remoto:11434"
    with pytest.raises(LLMError, match="https"):
        build_llm(cfg)
    cfg.bot.url = "https://ollama.com"
    assert isinstance(build_llm(cfg), OllamaLLM)
    cfg.bot.url = "http://127.0.0.1:11434"
    assert isinstance(build_llm(cfg), OllamaLLM)
    cfg.bot.backend = "api"
    cfg.bot.url = "http://api.exemplo.com/v1"
    with pytest.raises(LLMError, match="https"):
        build_llm(cfg)


def test_build_llm_selects_backends(monkeypatch):
    cfg = Config()
    cfg.bot.backend = "ollama"
    assert isinstance(build_llm(cfg), OllamaLLM)
    cfg.bot.backend = "stub"
    assert isinstance(build_llm(cfg), StubLLM)
    cfg.bot.backend = "api"
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    with pytest.raises(LLMError, match="LLM_API_KEY"):
        build_llm(cfg)
    monkeypatch.setenv("LLM_API_KEY", "k")
    assert isinstance(build_llm(cfg), OpenAICompatLLM)
    cfg.bot.backend = "outro"
    with pytest.raises(LLMError):
        build_llm(cfg)


def test_delayed_wraps_and_a_delay_past_the_timeout_acts_like_one():
    assert Delayed(StubLLM(), 0.01, timeout=5).ask("a", "q").startswith("[teste]")
    with pytest.raises(LLMError, match="não respondeu em 0.05 s"):
        Delayed(StubLLM(), 10, timeout=0.05).ask("a", "q")


def test_default_system_prompt_demands_brazilian_portuguese():
    assert "português do Brasil" in Config().bot.system_prompt


def test_end_to_end_followup_isolation_and_failure_through_the_real_bot():
    fake = FakeOllama(
        ollama_reply("Resposta 1 da Alice"),
        httpx.ConnectError("ollama parou"),
        ollama_reply("Resposta para Bob"),
        ollama_reply("Resposta 2 da Alice"),
    )
    llm = make_llm(fake)
    server = ChatServer(host="127.0.0.1", port=0)
    server.start()
    bot = BotClient("127.0.0.1", server.port, "bot", llm)
    thread = threading.Thread(target=bot.serve_forever, daemon=True)
    thread.start()
    try:
        wait_for(lambda: any(p.role == "bot" for p in server.participants()))
        alice, bob = Peer(server, "alice"), Peer(server, "bob")
        wait_for(lambda: alice.got(MsgType.WELCOME) and bob.got(MsgType.WELCOME))

        alice.say("@bot primeira pergunta")
        assert alice.wait(MsgType.BOT_RESP).content == "Resposta 1 da Alice"

        alice.say("@bot esta vai falhar")
        assert "conectar" in alice.wait(MsgType.BOT_ERR).content

        bob.say("@bot pergunta do bob")
        assert bob.wait(MsgType.BOT_RESP).content == "Resposta para Bob"
        alice.say("@bot continuação")
        assert alice.wait(MsgType.BOT_RESP, "Resposta 2 da Alice")

        contents = lambda i: [m["content"] for m in fake.requests[i]["messages"]]
        assert "primeira pergunta" not in " ".join(contents(2))  # bob sees nothing of alice's
        assert "primeira pergunta" in contents(3)  # alice's follow-up sees her first turn
        assert "esta vai falhar" not in " ".join(contents(3))  # the failed turn was not stored
    finally:
        bot.stop()
        thread.join(timeout=3)
        server.stop()
