"""Shared settings store used by both the Streamlit app and the floating windows."""
import json
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DECK_DIR = DATA_DIR / "deck"
SETTINGS_FILE = DATA_DIR / "settings.json"
DECK_FILE = DECK_DIR / "deck.json"

DATA_DIR.mkdir(exist_ok=True)
DECK_DIR.mkdir(exist_ok=True)
load_dotenv(ROOT / ".env")

LANGUAGES = {
    "en": "English",
    "hi": "Hindi (Devanagari)",
    "hinglish": "Hinglish (Roman script)",
}

DEFAULTS = {
    "resume_text": "",
    "resume_name": "",
    "job_description": "",
    "language": "en",            # answer language: en | hi | hinglish
    "speech_language": "auto",   # what the interviewer speaks: auto | en | hi
    "answer_style": "Natural",   # Natural | STAR | Technical | Short bullets
    "answer_length": "Medium",   # Short | Medium | Detailed
    # Free split: Groq for fast live answers, Gemini for images, scripts and feedback.
    "live_model": "groq:openai/gpt-oss-120b",
    "screenshot_model": "gemini:gemini-3.8-flash",
    "script_model": "gemini:gemini-3.8-flash",
    "practice_model": "gemini:gemini-3.8-flash",
    "script_tone": "Clear and confident",
    "script_seconds": 45,
    "hide_presenter_from_capture": True,
    "silence_seconds": 1.0,
}


def load_settings() -> dict:
    settings = dict(DEFAULTS)
    if SETTINGS_FILE.exists():
        try:
            settings.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
        except json.JSONDecodeError:
            pass
    for key in ("live_model", "screenshot_model", "script_model", "practice_model"):
        if ":" not in settings[key]:  # settings saved before multi-provider support
            settings[key] = f"claude:{settings[key]}"
    return settings


def save_settings(settings: dict) -> None:
    SETTINGS_FILE.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")


def update_settings(**changes) -> dict:
    settings = load_settings()
    settings.update(changes)
    save_settings(settings)
    return settings


def load_deck() -> dict | None:
    """Deck = {"name": str, "slides": [{"index", "text", "image", "script"}]}."""
    if DECK_FILE.exists():
        try:
            return json.loads(DECK_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None
    return None


def save_deck(deck: dict) -> None:
    DECK_FILE.write_text(json.dumps(deck, ensure_ascii=False, indent=2), encoding="utf-8")
