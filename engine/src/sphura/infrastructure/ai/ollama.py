"""Local vision LLM via Ollama. Everything stays on this machine."""

from __future__ import annotations

import base64
import contextlib
import json
import threading
from collections.abc import Iterator
from typing import Any

from sphura.infrastructure.ai.http import AIProviderError, get_json, post_json
from sphura.ports.ai import LLMRequest, LLMResponse, ProviderInfo

# Priorities for the shared local model: lower runs first
URGENT, NORMAL, BACKGROUND = 0, 5, 9
KEEP_ALIVE = "30m"  # stays loaded between jobs; reloading a 12B model costs ~10 s
# One context for nearly every call (a change reloads the model). Judge: ~3.7k text + 12
# images + 1.6k answer budget ~ 9.2k, so 8192 could cut long answers; 12288 always fits
BASE_CTX = 12288
IMAGE_TOKENS = 300  # per image, with margin (Gemma-family vision encoders use 256)
CHARS_PER_TOKEN = 2.5  # conservative: English ~4, romanized Hinglish ~3

_local = threading.local()


@contextlib.contextmanager
def llm_priority(level: int) -> Iterator[None]:
    """Calls made by this thread inside the block queue at `level` for the local model."""
    old = getattr(_local, "level", NORMAL)
    _local.level = level
    try:
        yield
    finally:
        _local.level = old


class _PriorityGate:
    """One request to the local model at a time; waiting callers go in priority order, so
    a highlight analysis's judge calls jump ahead of Lore indexing's frame batches."""

    def __init__(self) -> None:
        self._cv = threading.Condition()
        self._busy = False
        self._waiting: list[tuple[int, int]] = []
        self._seq = 0

    @contextlib.contextmanager
    def turn(self) -> Iterator[None]:
        level = getattr(_local, "level", NORMAL)
        with self._cv:
            self._seq += 1
            me = (level, self._seq)
            self._waiting.append(me)
            while self._busy or min(self._waiting) != me:
                self._cv.wait()
            self._waiting.remove(me)
            self._busy = True
        try:
            yield
        finally:
            with self._cv:
                self._busy = False
                self._cv.notify_all()


GATE = _PriorityGate()


def context_size(request: LLMRequest, cap: int) -> int:
    """BASE_CTX when the prompt plus the answer budget surely fits, else `cap` (the old
    fixed size), so no request gets a smaller window than before."""
    need = (len(request.system) + len(request.prompt)) / CHARS_PER_TOKEN
    need += IMAGE_TOKENS * len(request.images) + request.max_tokens + 256
    return BASE_CTX if need <= BASE_CTX < cap else cap


class OllamaProvider:
    max_concurrency = 1  # one model on one GPU: parallel requests just queue

    def __init__(self, host: str, model: str, num_ctx: int = 16384) -> None:
        self._host = host.rstrip("/")
        self.model = model
        self.num_ctx = num_ctx  # upper bound; most calls use BASE_CTX

    @property
    def info(self) -> ProviderInfo:
        return ProviderInfo(name=f"ollama/{self.model}", runs_locally=True)

    def problem(self) -> str | None:
        """None if ready; otherwise what's wrong and how to fix it."""
        try:
            tags = get_json(f"{self._host}/api/tags")
        except Exception:
            return f"Ollama isn't running at {self._host}. Start the Ollama app, then retry."
        names = {m.get("name", "") for m in tags.get("models", [])}
        if self.model in names or f"{self.model}:latest" in names:
            return None
        have = ", ".join(sorted(names)) or "none"
        return (
            f"model '{self.model}' isn't installed (installed: {have}). "
            f"Run: ollama pull {self.model}"
        )

    def available(self) -> bool:
        return self.problem() is None

    def complete(self, request: LLMRequest) -> LLMResponse:
        # Ollama has no interleaved text/image parts: list frame labels in the prompt instead
        labels = "\n".join(f"Image {i + 1}: {img.label}" for i, img in enumerate(request.images))
        msg: dict[str, Any] = {
            "role": "user",
            "content": f"{labels}\n\n{request.prompt}" if labels else request.prompt,
            "images": [base64.b64encode(img.jpeg).decode() for img in request.images],
        }
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": request.system}, msg],
            "stream": False,
            # Thinking models (e.g. gemma4) otherwise spend the whole budget reasoning and
            # return an empty answer; some only drop to a minimal level, so leave headroom
            "think": False,
            "options": {
                "temperature": request.temperature,  # 0: same input, same verdict
                **({"top_p": 0.95} if request.temperature else {}),
                "num_predict": request.max_tokens + 1024,
                # Fixed size as before: a smaller window cut judge answers short on the
                # real model (images cost more tokens than estimated). Defaults to 4k.
                "num_ctx": self.num_ctx,
            },
        }
        if request.json_schema:
            body["format"] = request.json_schema
        with GATE.turn():
            resp = self._post(body)
            opts = body["options"]
            if opts["num_ctx"] < self.num_ctx and _ran_out(resp, opts["num_predict"]):
                opts["num_ctx"] = self.num_ctx  # estimate was short: redo at the old size
                resp = self._post(body)
            if request.json_schema and _broken_json(resp):
                # Greedy decoding can loop ("a journey of... a journey of...") until the
                # budget runs out mid-string. Retry once with a repeat penalty; thinking
                # is left off because it loops the same way and returns nothing.
                retry = {**body}
                retry["options"] = {
                    **body["options"],
                    "temperature": 0.3,
                    "repeat_penalty": 1.3,
                    "repeat_last_n": 256,
                }
                again = self._post(retry)
                if _answer(again) and not _broken_json(again):
                    resp = again
        message = resp.get("message") or {}
        text = str(message.get("content") or "").strip()
        if not text:
            thinking = len(str(message.get("thinking") or ""))
            raise AIProviderError(
                f"{self.model} returned an empty answer "
                f"(done_reason={resp.get('done_reason')}, thinking={thinking} chars)"
            )
        return LLMResponse(
            text, int(resp.get("prompt_eval_count", 0)), int(resp.get("eval_count", 0))
        )

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        url = f"{self._host}/api/chat"
        try:
            return post_json(url, body, timeout_s=600, retries=1)
        except AIProviderError as e:
            if e.status != 400 or "think" not in str(e).lower():
                raise
            body.pop("think")  # model without thinking support rejected the flag
            return post_json(url, body, timeout_s=600, retries=1)


def _ran_out(resp: dict[str, Any], num_predict: int) -> bool:
    """Stopped by the context window, not by the answer budget or a normal end."""
    return resp.get("done_reason") == "length" and int(resp.get("eval_count", 0)) < num_predict


def _answer(resp: dict[str, Any]) -> str:
    return str((resp.get("message") or {}).get("content") or "").strip()


def _broken_json(resp: dict[str, Any]) -> bool:
    text = _answer(resp)
    if not text:
        return False  # handled by the empty-answer error
    try:
        json.loads(text)
    except ValueError:
        return True
    return False
