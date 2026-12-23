"""One interface over three AI providers, with automatic fallback.

Model ids look like "provider:model", e.g. "gemini:gemini-3.8-flash".
Messages use one internal format: {"role": "user"|"assistant", "content": str | [blocks]}
where a block is {"type": "text", "text": ...} or an image block from image_block().
"""
import base64
import os
from typing import Iterator

# ---------------------------------------------------------------- Model catalog

MODELS = {
    "gemini:gemini-3.8-flash": "Gemini 3.8 Flash · free · smart, reads images",
    "gemini:gemini-3.5-flash-lite": "Gemini 3.5 Flash-Lite · free · fastest Gemini, reads images",
    "groq:openai/gpt-oss-120b": "Groq GPT-OSS 120B · free · very fast",
    "groq:openai/gpt-oss-20b": "Groq GPT-OSS 20B · free · fastest",
    "groq:qwen/qwen3.8-27b": "Groq Qwen 3.8 27B · free · reads images (preview)",
    "claude:claude-opus-5-5": "Claude Opus 5.5 · paid · best quality",
    "claude:claude-sonnet-5-5": "Claude Sonnet 5.5 · paid · balanced",
    "claude:claude-haiku-5-5": "Claude Haiku 5.5 · paid · fast",
}

VISION_MODELS = {
    "gemini:gemini-3.8-flash", "gemini:gemini-3.5-flash-lite", "groq:qwen/qwen3.8-27b",
    "claude:claude-opus-5-5", "claude:claude-sonnet-5-5", "claude:claude-haiku-5-5",
}

# Backup order per task: the first usable model that isn't the chosen one is the fallback.
BACKUPS = {
    "live": ["gemini:gemini-3.5-flash-lite", "groq:openai/gpt-oss-20b",
             "groq:openai/gpt-oss-120b", "gemini:gemini-3.8-flash"],
    "screenshot": ["groq:qwen/qwen3.8-27b", "gemini:gemini-3.5-flash-lite",
                   "gemini:gemini-3.8-flash"],
    "script": ["groq:qwen/qwen3.8-27b", "gemini:gemini-3.5-flash-lite",
               "gemini:gemini-3.8-flash"],
    "practice": ["groq:openai/gpt-oss-120b", "gemini:gemini-3.5-flash-lite",
                 "gemini:gemini-3.8-flash"],
}
NEEDS_VISION = {"screenshot"}  # scripts work without images (text-only backup is fine)

KEY_ENV = {"gemini": "GEMINI_API_KEY", "groq": "GROQ_API_KEY", "claude": "ANTHROPIC_API_KEY"}


def provider(model_id: str) -> str:
    return model_id.split(":", 1)[0]


def has_key(model_id: str) -> bool:
    p = provider(model_id)
    if p == "gemini":
        return bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
    return bool(os.getenv(KEY_ENV[p]))


def normalize(model_id: str) -> str:
    """Accept old settings that stored bare Claude ids."""
    if ":" not in model_id:
        model_id = f"claude:{model_id}"
    return model_id if model_id in MODELS else "gemini:gemini-3.8-flash"


def models_for(task: str, chosen: str) -> list[str]:
    """Chosen model first, then one backup from a different provider when possible."""
    chosen = normalize(chosen)
    order = [chosen]
    candidates = [m for m in BACKUPS[task] if m != chosen and has_key(m)]
    if task in NEEDS_VISION:
        candidates = [m for m in candidates if m in VISION_MODELS]
    other_provider = [m for m in candidates if provider(m) != provider(chosen)]
    backup = (other_provider or candidates)[:1]
    return order + backup


# ---------------------------------------------------------------- Images

def image_block(image_bytes: bytes, media_type: str = "image/jpeg") -> dict:
    return {"type": "image", "media_type": media_type,
            "data": base64.standard_b64encode(image_bytes).decode("utf-8")}


def _strip_images(messages: list) -> list:
    out = []
    for m in messages:
        if isinstance(m["content"], list):
            m = {**m, "content": [b for b in m["content"] if b["type"] != "image"]
                 or [{"type": "text", "text": "(image omitted)"}]}
        out.append(m)
    return out


def _blocks(content) -> list[dict]:
    return [{"type": "text", "text": content}] if isinstance(content, str) else content


# ---------------------------------------------------------------- Providers

_clients: dict = {}


def _groq_stream(model: str, system: str, messages: list, effort: str,
                 max_tokens: int) -> Iterator[str]:
    from groq import Groq
    client = _clients.setdefault("groq", Groq())
    msgs = [{"role": "system", "content": system}]
    for m in messages:
        if isinstance(m["content"], str):
            msgs.append({"role": m["role"], "content": m["content"]})
            continue
        parts = []
        for b in m["content"]:
            if b["type"] == "text":
                parts.append({"type": "text", "text": b["text"]})
            else:
                parts.append({"type": "image_url", "image_url": {
                    "url": f"data:{b['media_type']};base64,{b['data']}"}})
        msgs.append({"role": m["role"], "content": parts})

    kwargs = dict(model=model, messages=msgs, stream=True,
                  max_completion_tokens=min(max_tokens, 16384 if "qwen" in model else 32768))
    if model.startswith("openai/gpt-oss"):
        kwargs["reasoning_effort"] = effort if effort in ("low", "medium", "high") else "low"
    for chunk in client.chat.completions.create(**kwargs):
        if chunk.choices and chunk.choices[0].delta.content:
            yield chunk.choices[0].delta.content


def _gemini_stream(model: str, system: str, messages: list, effort: str,
                   max_tokens: int) -> Iterator[str]:
    from google import genai
    from google.genai import types
    if "gemini" not in _clients:
        key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        _clients["gemini"] = genai.Client(api_key=key)
    client = _clients["gemini"]
    contents = []
    for m in messages:
        parts = []
        for b in _blocks(m["content"]):
            if b["type"] == "text":
                parts.append(types.Part.from_text(text=b["text"]))
            else:
                parts.append(types.Part.from_bytes(data=base64.b64decode(b["data"]),
                                                   mime_type=b["media_type"]))
        contents.append(types.Content(role="model" if m["role"] == "assistant" else "user",
                                      parts=parts))
    config = types.GenerateContentConfig(system_instruction=system,
                                         max_output_tokens=min(max_tokens, 65536))
    for chunk in client.models.generate_content_stream(model=model, contents=contents,
                                                       config=config):
        if chunk.text:
            yield chunk.text


_CLAUDE_FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5"}


def _claude_stream(model: str, system: str, messages: list, effort: str,
                   max_tokens: int) -> Iterator[str]:
    import anthropic
    client = _clients.setdefault("claude", anthropic.Anthropic())
    msgs = []
    for m in messages:
        blocks = []
        for b in _blocks(m["content"]):
            if b["type"] == "text":
                blocks.append(b)
            else:
                blocks.append({"type": "image", "source": {
                    "type": "base64", "media_type": b["media_type"], "data": b["data"]}})
        msgs.append({"role": m["role"], "content": blocks})
    kwargs = dict(
        model=model, max_tokens=max_tokens, messages=msgs,
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        output_config={"effort": effort},
    )
    if model in _CLAUDE_FALLBACK_MODELS:  # server-side retry on another model if refused
        kwargs["betas"] = ["server-side-fallback-2026-07-01"]
        kwargs["fallbacks"] = "default"
    with client.beta.messages.stream(**kwargs) as stream:
        yield from stream.text_stream
        final = stream.get_final_message()
    if final.stop_reason == "refusal":
        yield "\n\n[The model declined to answer this.]"


_PROVIDERS = {"groq": _groq_stream, "gemini": _gemini_stream, "claude": _claude_stream}


# ---------------------------------------------------------------- Public API

def stream_text(system: str, messages: list, task: str, chosen: str, effort: str = "low",
                max_tokens: int = 8000) -> Iterator[str]:
    """Stream an answer from the chosen model; if it fails before producing any text
    (rate limit, outage, missing key), retry once on the backup model."""
    models = models_for(task, chosen)
    last_error: Exception | None = None
    failures: list[str] = []
    for attempt, model_id in enumerate(models):
        prov, model = model_id.split(":", 1)
        msgs = messages if model_id in VISION_MODELS else _strip_images(messages)
        produced = False
        try:
            if attempt > 0:
                yield f"_({friendly_error(last_error)} Switched to {MODELS[model_id].split(' · ')[0]}.)_\n\n"
            if prov != "claude" and not has_key(model_id):  # Claude may use `ant auth login`
                raise RuntimeError(f"{prov.title()} key missing - add {KEY_ENV[prov]} to .env.")
            for chunk in _PROVIDERS[prov](model, system, msgs, effort, max_tokens):
                produced = True
                yield chunk
            return
        except Exception as e:  # noqa: BLE001
            if produced:
                yield f"\n\n**{friendly_error(e)}**"
                return
            last_error = e
            failures.append(friendly_error(e))
    raise RuntimeError(" | ".join(dict.fromkeys(failures)))  # every model failed


def complete_text(system: str, messages: list, task: str, chosen: str, effort: str = "medium",
                  max_tokens: int = 8000) -> str:
    return "".join(stream_text(system, messages, task, chosen, effort, max_tokens))


def friendly_error(err: Exception | None) -> str:
    if err is None:
        return "Unknown error."
    name = type(err).__name__
    module = type(err).__module__
    code = getattr(err, "status_code", None) or getattr(err, "code", None)
    where = ("Gemini" if "google" in module else "Groq" if "groq" in module
             else "Claude" if "anthropic" in module else "")
    if code in (401, 403) or "Authentication" in name or "PermissionDenied" in name:
        return f"{where} key missing or invalid - check the .env file."
    if code == 429 or "RateLimit" in name:
        return f"{where} free limit reached for now."
    if "Connection" in name or "Timeout" in name:
        return f"Could not reach {where or 'the AI service'} - check your internet."
    if isinstance(err, RuntimeError):
        return str(err)
    msg = str(err)
    return f"{where} error: {msg[:200]}" if where else f"Error: {msg[:200]}"
