"""Speech-to-text with Groq's hosted Whisper large-v3 (fast, good at Hindi, no GPU needed)."""
import os

from groq import Groq

WHISPER_MODEL = "whisper-large-v3"

_client: Groq | None = None


def _groq() -> Groq:
    global _client
    if _client is None:
        if not os.getenv("GROQ_API_KEY"):
            raise RuntimeError("GROQ_API_KEY is missing - add it to the .env file.")
        _client = Groq()
    return _client


def transcribe(wav_bytes: bytes, language: str = "auto") -> str:
    """language: 'auto', 'en' or 'hi'."""
    kwargs = {
        "file": ("speech.wav", wav_bytes),
        "model": WHISPER_MODEL,
        "response_format": "text",
        "temperature": 0.0,
    }
    if language in ("en", "hi"):
        kwargs["language"] = language
    result = _groq().audio.transcriptions.create(**kwargs)
    text = result if isinstance(result, str) else getattr(result, "text", "")
    return text.strip()


# Whisper sometimes "hears" these on silence/music - ignore them.
_HALLUCINATIONS = {
    "thank you.", "thanks for watching!", "thank you for watching.", "you", ".",
    "bye.", "subscribe", "धन्यवाद", "धन्यवाद।",
}


def is_meaningful(text: str) -> bool:
    t = text.strip().lower()
    return len(t) > 3 and t not in _HALLUCINATIONS and len(t.split()) >= 2
