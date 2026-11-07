from __future__ import annotations

import base64
import os
import time
from dataclasses import dataclass
from pathlib import PurePath
from typing import Protocol

import httpx

from bot import artifacts
from bot.history import History
from common.config import BotConfig, Config

# Defensive cap on one raw model answer. Generated documents live inside the answer, so it is generous;
# the text shown in the chat is shortened separately (bot_client.MAX_ANSWER_CHARS).
MAX_RAW_ANSWER_CHARS = 200_000
MAX_TEXT_ATTACHMENT_CHARS = 200_000

FILE_INSTRUCTIONS = (
    "Arquivos: quando o usuário pedir um arquivo, relatório, PDF, documento, ata ou tabela para baixar, "
    'crie-o dentro de um bloco <arquivo nome="NOME.EXT"> ... </arquivo>. Para .pdf, escreva o conteúdo em '
    "Markdown (ele é convertido em PDF). Para .md, .txt, .csv, .json, .html ou código, escreva o próprio "
    f"conteúdo do arquivo. Dentro de um arquivo, a linha {artifacts.PLACEHOLDER} é substituída pela transcrição "
    "exata do chat: use-a em atas e transcrições em vez de copiar as mensagens, e escreva resumos e análises "
    "normalmente. Fora do bloco, responda com uma frase curta, sem explicar esse formato. "
    "Só gere arquivos quando pedirem."
)

_TEXT_MIMES = {
    "application/json", "application/xml", "application/x-yaml", "application/yaml", "application/javascript",
    "application/sql", "application/x-sh", "application/toml", "application/csv",
}
_TEXT_SUFFIXES = {
    ".txt", ".md", ".csv", ".json", ".xml", ".yaml", ".yml", ".toml", ".ini", ".log", ".py", ".js", ".ts", ".java",
    ".c", ".h", ".cpp", ".go", ".rs", ".sql", ".html", ".htm", ".css", ".sh", ".tex",
}


class LLMError(Exception):
    """The LLM could not answer. The message is a short pt-BR reason shown to the requester."""


@dataclass(frozen=True)
class Attachment:
    name: str
    mime: str
    data: bytes

    @property
    def is_text(self) -> bool:
        return (
            self.mime.startswith("text/")
            or self.mime in _TEXT_MIMES
            or PurePath(self.name).suffix.lower() in _TEXT_SUFFIXES
        )


class LLM(Protocol):
    def ask(
        self,
        user: str,
        question: str,
        *,
        context: str = "",
        attachments: tuple[Attachment, ...] = (),
        quote: tuple[str, str] | None = None,
    ) -> str: ...


def compose_user_turn(
    question: str, quote: tuple[str, str] | None, attachments: tuple[Attachment, ...]
) -> tuple[str, str, list[Attachment]]:
    """Returns (text sent to the model, compact text remembered in history, attachments that are not text)."""
    lead = f"(O usuário está respondendo a esta mensagem de {quote[0]}: «{quote[1]}»)\n\n" if quote else ""
    question = question.strip() or ("Analise o(s) arquivo(s) anexado(s) e diga o que contém." if attachments else "")
    inline, notes, binary = [], [], []
    for attachment in attachments:
        notes.append(f"[anexo: {attachment.name}]")
        if attachment.is_text:
            text = attachment.data.decode("utf-8", errors="replace")
            if len(text) > MAX_TEXT_ATTACHMENT_CHARS:
                text = text[:MAX_TEXT_ATTACHMENT_CHARS] + "\n[… arquivo truncado …]"
            inline.append(f'\n\n[Arquivo anexado: {attachment.name}]\n"""\n{text}\n"""')
        else:
            binary.append(attachment)
    return lead + question + "".join(inline), (lead + question + " " + " ".join(notes)).strip(), binary


class StubLLM:
    """Canned answers for exercising the routing without a model.

    Commands: "/erro" fails, "/contexto" echoes the context it was given, "/arquivo" asks for a PDF.
    """

    def ask(
        self,
        user: str,
        question: str,
        *,
        context: str = "",
        attachments: tuple[Attachment, ...] = (),
        quote: tuple[str, str] | None = None,
    ) -> str:
        if question.startswith("/erro"):
            raise LLMError("Falha simulada pelo modo de teste")
        if question.startswith("/contexto"):
            return context or "(sem contexto)"
        if question.startswith("/arquivo"):
            return (
                'Aqui está o arquivo de teste.\n<arquivo nome="teste.pdf">\n# Documento de teste\n\n'
                f"Pedido por **{user}**.\n\n## Conversa\n\n{artifacts.PLACEHOLDER}\n</arquivo>"
            )
        extras = ""
        if attachments:
            extras += f" Recebi {len(attachments)} anexo(s): " + ", ".join(f"{a.name} ({len(a.data)} B)" for a in attachments) + "."
        if quote:
            extras += f" Em resposta a {quote[0]}: «{quote[1]}»."
        return f"[teste] {user}, você perguntou: {question}{extras}"


class Delayed:
    """Demo helper (--llm-delay): slows any backend; a delay past the timeout behaves like a timeout."""

    def __init__(self, inner: LLM, seconds: float, timeout: float) -> None:
        self._inner = inner
        self._seconds = seconds
        self._timeout = timeout

    def ask(self, user: str, question: str, **extras) -> str:
        if self._seconds >= self._timeout:
            time.sleep(self._timeout)
            raise LLMError(timeout_message(self._timeout))
        time.sleep(self._seconds)
        return self._inner.ask(user, question, **extras)


def timeout_message(timeout: float) -> str:
    return f"O modelo não respondeu em {timeout:g} s"


class ChatBackend:
    """History + system prompt around a chat-completion HTTP API; subclasses speak the wire format."""

    def __init__(
        self,
        system_prompt: str,
        timeout: float,
        history: History | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self._system_prompt = system_prompt
        self._timeout = timeout
        self._history = history or History()
        self._client = client or httpx.Client()

    def ask(
        self,
        user: str,
        question: str,
        *,
        context: str = "",
        attachments: tuple[Attachment, ...] = (),
        quote: tuple[str, str] | None = None,
    ) -> str:
        prompt, remembered, binary = compose_user_turn(question, quote, attachments)
        system = "\n\n".join(part for part in (self._system_prompt, FILE_INSTRUCTIONS, context) if part)
        messages = [
            {"role": "system", "content": system},
            *self._history.snapshot(user),
            {"role": "user", "content": prompt},
        ]
        answer = self._complete(messages, binary).strip()
        if not answer:
            raise LLMError("O modelo devolveu uma resposta vazia")
        if len(answer) > MAX_RAW_ANSWER_CHARS:
            answer = answer[: MAX_RAW_ANSWER_CHARS - 1] + "…"
        # Only successful turns are remembered, and without the (possibly huge) generated files.
        visible, generated = artifacts.extract(answer)
        notes = "".join(f"\n[arquivo gerado: {name}]" for name, _ in generated)
        self._history.add_turn(user, remembered, visible + notes)
        return answer

    def _complete(self, messages: list[dict[str, str]], binary: list[Attachment]) -> str:
        raise NotImplementedError

    @staticmethod
    def _reject_binary(binary: list[Attachment], backend: str) -> None:
        if binary:
            raise LLMError(f"{backend} não aceita anexos desse tipo ('{binary[0].name}'); envie arquivos de texto")

    def _post(self, url: str, payload: dict, headers: dict[str, str] | None = None) -> dict:
        try:
            response = self._client.post(url, json=payload, headers=headers, timeout=self._timeout)
        except httpx.TimeoutException:
            raise LLMError(timeout_message(self._timeout)) from None
        except httpx.ConnectError:
            raise LLMError(f"Não foi possível conectar ao serviço do modelo ({self._origin(url)})") from None
        except httpx.HTTPError as exc:
            raise LLMError(f"Falha de rede ao consultar o modelo ({exc.__class__.__name__})") from None
        if response.status_code != 200:
            raise LLMError(self._http_error(response))
        try:
            return response.json()
        except ValueError:
            raise LLMError("Resposta inválida do modelo") from None

    @staticmethod
    def _origin(url: str) -> str:
        parsed = httpx.URL(url)
        return f"{parsed.host}:{parsed.port}" if parsed.port else parsed.host

    def _http_error(self, response: httpx.Response) -> str:
        if response.status_code == 402:
            return "O serviço do modelo exige créditos ou assinatura (HTTP 402)"
        return f"O serviço do modelo respondeu com erro HTTP {response.status_code}"


class OllamaLLM(ChatBackend):
    """Ollama's native /api/chat. Local Ollama needs no key; Ollama Cloud (https://ollama.com) needs one."""

    def __init__(
        self, url: str, model: str, system_prompt: str, timeout: float, api_key: str | None = None, **kwargs
    ) -> None:
        super().__init__(system_prompt, timeout, **kwargs)
        self._url = url.rstrip("/") + "/api/chat"
        self._model = model
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else None

    def _complete(self, messages: list[dict[str, str]], binary: list[Attachment]) -> str:
        self._reject_binary(binary, "Este modelo")
        payload = {"model": self._model, "messages": messages, "stream": False}
        data = self._post(self._url, payload, self._headers)
        try:
            return data["message"]["content"]
        except (KeyError, TypeError):
            raise LLMError("Resposta inválida do modelo") from None

    def _http_error(self, response: httpx.Response) -> str:
        if response.status_code in (401, 403) and self._headers:
            return f"O serviço recusou a chave de acesso (HTTP {response.status_code})"
        if response.status_code == 404:
            if self._headers:
                return f"Modelo '{self._model}' não encontrado no serviço (confira o nome em /api/tags)"
            return f"Modelo '{self._model}' não encontrado no Ollama (execute: ollama pull {self._model})"
        return super()._http_error(response)


GEMINI_BLOCK_REASONS = {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"}
GEMINI_INLINE_PREFIXES = ("image/", "audio/", "video/")
GEMINI_MAX_INLINE_BYTES = 14 * 1024 * 1024  # the API limits a whole inline request to about 20 MB (base64 grows it by a third)


class GeminiLLM(ChatBackend):
    """Google Gemini's generateContent API (key from Google AI Studio, sent in X-goog-api-key)."""

    def __init__(
        self, url: str, model: str, system_prompt: str, timeout: float, api_key: str, **kwargs
    ) -> None:
        super().__init__(system_prompt, timeout, **kwargs)
        self._url = f"{url.rstrip('/')}/models/{model}:generateContent"
        self._model = model
        # A header, never the URL: URLs end up in logs and error messages.
        self._headers = {"x-goog-api-key": api_key}

    def _complete(self, messages: list[dict[str, str]], binary: list[Attachment]) -> str:
        contents = [
            # Gemini calls the assistant role "model" and takes the system prompt separately.
            {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
            for m in messages
            if m["role"] != "system"
        ]
        contents[-1]["parts"] += self._inline_parts(binary)
        payload: dict = {"contents": contents}
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        return self._extract_text(self._post(self._url, payload, self._headers))

    @staticmethod
    def _inline_parts(binary: list[Attachment]) -> list[dict]:
        if sum(len(a.data) for a in binary) > GEMINI_MAX_INLINE_BYTES:
            raise LLMError("Os anexos são grandes demais para o Gemini (máximo de cerca de 14 MB no total)")
        parts = []
        for attachment in binary:
            if attachment.mime != "application/pdf" and not attachment.mime.startswith(GEMINI_INLINE_PREFIXES):
                raise LLMError(
                    f"O Gemini não aceita arquivos do tipo {attachment.mime} ('{attachment.name}'); "
                    "envie texto, PDF, imagem, áudio ou vídeo"
                )
            data = base64.b64encode(attachment.data).decode("ascii")
            parts.append({"inline_data": {"mime_type": attachment.mime, "data": data}})
        return parts

    @staticmethod
    def _extract_text(data: dict) -> str:
        try:
            candidates = data.get("candidates") or []
            if not candidates:
                reason = (data.get("promptFeedback") or {}).get("blockReason")
                if reason:
                    raise LLMError(f"O Gemini bloqueou a pergunta ({reason})")
                raise LLMError("Resposta inválida do modelo")
            candidate = candidates[0]
            parts = (candidate.get("content") or {}).get("parts") or []
            text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
            if not text.strip() and candidate.get("finishReason") in GEMINI_BLOCK_REASONS:
                raise LLMError("O Gemini bloqueou a resposta por política de segurança")
            return text
        except (AttributeError, TypeError):
            raise LLMError("Resposta inválida do modelo") from None

    def _http_error(self, response: httpx.Response) -> str:
        code = response.status_code
        try:
            detail = str(response.json()["error"]["message"]).lower()
        except (ValueError, KeyError, TypeError):
            detail = ""
        if code == 400 and "api key" in detail:
            return "O Google recusou a chave de acesso (HTTP 400)"
        if code in (401, 403):
            return f"O Gemini negou o acesso (HTTP {code}); confira a chave e se a API está habilitada"
        if code == 404:
            return f"Modelo '{self._model}' não encontrado no Gemini"
        if code == 429:
            return "Limite de uso do Gemini excedido; tente novamente em instantes"
        if code in (500, 503):
            return f"O Gemini está sobrecarregado ou indisponível (HTTP {code})"
        return super()._http_error(response)


def key_is_safe_to_send(url: str) -> bool:
    """A key may only travel over TLS, or to this machine."""
    parsed = httpx.URL(url)
    return parsed.scheme == "https" or parsed.host in ("127.0.0.1", "localhost", "::1")


class OpenAICompatLLM(ChatBackend):
    """Any /chat/completions-style API; the key comes from the LLM_API_KEY environment variable."""

    def __init__(self, url: str, model: str, system_prompt: str, timeout: float, api_key: str, **kwargs) -> None:
        super().__init__(system_prompt, timeout, **kwargs)
        self._url = url.rstrip("/") + "/chat/completions"
        self._model = model
        self._headers = {"Authorization": f"Bearer {api_key}"}

    def _complete(self, messages: list[dict[str, str]], binary: list[Attachment]) -> str:
        self._reject_binary(binary, "Este serviço")
        data = self._post(self._url, {"model": self._model, "messages": messages}, self._headers)
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise LLMError("Resposta inválida do modelo") from None

    def _http_error(self, response: httpx.Response) -> str:
        if response.status_code in (401, 403):
            return f"A API recusou a chave de acesso (HTTP {response.status_code})"
        if response.status_code == 429:
            return "Limite de uso da API excedido"
        return super()._http_error(response)


def api_key_for(bot: BotConfig, required: bool) -> str | None:
    key = os.environ.get("LLM_API_KEY", "").strip()
    if not key:
        if required:
            raise LLMError(f"Defina a variável de ambiente LLM_API_KEY (no .env) para usar bot.backend = \"{bot.backend}\"")
        return None
    if not key_is_safe_to_send(bot.url):
        raise LLMError("Recuso enviar a LLM_API_KEY por HTTP sem criptografia; use uma URL https://")
    return key


def build_llm(cfg: Config, delay: float = 0.0) -> LLM:
    bot = cfg.bot
    history = History(bot.history_turns)
    if bot.backend == "stub":
        llm: LLM = StubLLM()
    elif bot.backend == "ollama":
        llm = OllamaLLM(
            bot.url, bot.model, bot.system_prompt, bot.timeout, api_key_for(bot, required=False), history=history
        )
    elif bot.backend == "gemini":
        llm = GeminiLLM(
            bot.url, bot.model, bot.system_prompt, bot.timeout, api_key_for(bot, required=True), history=history
        )
    elif bot.backend == "api":
        llm = OpenAICompatLLM(
            bot.url, bot.model, bot.system_prompt, bot.timeout, api_key_for(bot, required=True), history=history
        )
    else:
        raise LLMError(f"Backend desconhecido: '{bot.backend}' (use ollama, gemini, api ou stub)")
    return Delayed(llm, delay, bot.timeout) if delay > 0 else llm
