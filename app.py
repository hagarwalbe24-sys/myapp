"""Main app (Streamlit): profile, settings, presenter scripts, practice, and launcher.

Run:  streamlit run app.py
"""
import hmac
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import streamlit as st

from core import config, llm
from core.config import DECK_DIR, DEFAULTS, LANGUAGES, ROOT
from core.llm import MODELS, VISION_MODELS, normalize
from core.documents import parse_deck, resume_to_text

st.set_page_config(page_title="Copilot", page_icon="🦜", layout="wide")

# On Streamlit Cloud, keys come from st.secrets; locally from .env.
for key in ("GROQ_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY", "APP_PASSWORD"):
    try:
        if key in st.secrets and not os.getenv(key):
            os.environ[key] = st.secrets[key]
    except Exception:  # no secrets file locally
        pass

IS_LOCAL_WINDOWS = sys.platform == "win32"
# Hosted (Linux) = many visitors: keep each visitor's resume/settings/deck in their own
# browser session instead of the shared data/ files used on your own PC.
CLOUD = not IS_LOCAL_WINDOWS or os.getenv("COPILOT_CLOUD") == "1"

# Optional password (set APP_PASSWORD in secrets) so strangers can't use your API limits.
_password = os.getenv("APP_PASSWORD", "")
if _password and not st.session_state.get("authed"):
    st.title("🦜 Copilot")
    entered = st.text_input("Password", type="password")
    if entered and hmac.compare_digest(entered, _password):
        st.session_state["authed"] = True
        st.rerun()
    if entered:
        st.error("Wrong password.")
    st.stop()

if CLOUD:
    if "settings" not in st.session_state:
        st.session_state["settings"] = dict(DEFAULTS)
        st.session_state["deck_dir"] = Path(tempfile.gettempdir()) / "copilot" / uuid.uuid4().hex

    def load_settings() -> dict:
        return st.session_state["settings"]

    def save_settings(s: dict) -> None:
        st.session_state["settings"] = s

    def load_deck() -> dict | None:
        return st.session_state.get("deck")

    def save_deck(d: dict) -> None:
        st.session_state["deck"] = d

    deck_dir = st.session_state["deck_dir"]
else:
    load_settings, save_settings = config.load_settings, config.save_settings
    load_deck, save_deck = config.load_deck, config.save_deck
    deck_dir = DECK_DIR

settings = load_settings()

st.title("🦜 Copilot")
st.caption("Live answers · screenshot answers · presenter scripts · Hindi & English")
if CLOUD:
    st.info("Online version: your resume, settings and slides stay in this browser tab only "
            "and are cleared when you close it. Download the app to use the floating assistant.")

tab_profile, tab_settings, tab_presenter, tab_practice, tab_launch = st.tabs(
    ["👤 Resume & job", "⚙️ Settings", "🎤 Presenter", "🧪 Practice", "🚀 Launch"]
)

# ---------------------------------------------------------------- Resume & job
with tab_profile:
    st.subheader("Resume")
    if settings["resume_name"]:
        st.success(f"Saved resume: **{settings['resume_name']}** "
                   f"({len(settings['resume_text'])} characters)")
    upload = st.file_uploader("Upload resume (PDF, DOCX or TXT)", type=["pdf", "docx", "txt"])
    if upload is not None and upload.name != settings["resume_name"]:
        try:
            settings["resume_text"] = resume_to_text(upload.name, upload.getvalue())
            settings["resume_name"] = upload.name
            save_settings(settings)
            st.success("Resume saved. The floating assistant will use it automatically.")
        except Exception as e:  # noqa: BLE001
            st.error(f"Could not read the resume: {e}")

    with st.expander("View / edit resume text"):
        edited = st.text_area("Resume text", settings["resume_text"], height=300,
                              label_visibility="collapsed")
        if st.button("Save resume text"):
            settings["resume_text"] = edited
            save_settings(settings)
            st.success("Saved.")

    st.subheader("Job description")
    jd = st.text_area("Paste the job description (optional)", settings["job_description"],
                      height=200)
    if st.button("Save job description"):
        settings["job_description"] = jd
        save_settings(settings)
        st.success("Saved.")

# ---------------------------------------------------------------- Settings
with tab_settings:
    c1, c2 = st.columns(2)
    with c1:
        st.subheader("Language")
        settings["language"] = st.radio(
            "Answer language", list(LANGUAGES), format_func=LANGUAGES.get,
            index=list(LANGUAGES).index(settings["language"]),
        )
        speech_opts = {"auto": "Auto-detect", "en": "English", "hi": "Hindi"}
        settings["speech_language"] = st.radio(
            "Language the other person speaks", list(speech_opts), format_func=speech_opts.get,
            index=list(speech_opts).index(settings["speech_language"]), horizontal=True,
        )
        st.subheader("Answers")
        styles = ["Natural", "STAR", "Technical", "Short bullets"]
        settings["answer_style"] = st.selectbox("Style", styles,
                                                index=styles.index(settings["answer_style"]))
        lengths = ["Short", "Medium", "Detailed"]
        settings["answer_length"] = st.select_slider("Length", lengths,
                                                     value=settings["answer_length"])
        settings["silence_seconds"] = st.slider(
            "Pause that ends a question (seconds)", 0.5, 2.5, float(settings["silence_seconds"]),
            0.1, help="Lower = faster answers, but may cut long questions in half.")
    with c2:
        st.subheader("Models")
        all_ids = list(MODELS)
        vision_ids = [m for m in all_ids if m in VISION_MODELS]
        for field, label, ids in [("live_model", "Live answers", all_ids),
                                  ("screenshot_model", "Screenshot answers", vision_ids),
                                  ("script_model", "Presenter scripts", all_ids),
                                  ("practice_model", "Practice", all_ids)]:
            current = normalize(settings[field])
            settings[field] = st.selectbox(label, ids, format_func=MODELS.get,
                                           index=ids.index(current) if current in ids else 0)
        st.caption("If a model hits its free limit, the app switches to a backup automatically.")

        st.subheader("API keys")
        st.write("Groq (speech-to-text + live answers):",
                 "✅ set" if os.getenv("GROQ_API_KEY") else "❌ missing - add GROQ_API_KEY to .env")
        st.write("Gemini (screenshots, scripts, practice):",
                 "✅ set" if (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
                 else "❌ missing - add GEMINI_API_KEY to .env")
        st.write("Claude (optional, paid):",
                 "✅ set" if os.getenv("ANTHROPIC_API_KEY") else "➖ not set")
        st.caption("Keys are set in the host's Secrets settings." if CLOUD else
                   f"Keys live in `{ROOT / '.env'}`. Restart the app after editing.")

    if st.button("💾 Save settings", type="primary"):
        save_settings(settings)
        st.success("Settings saved. The floating windows pick them up on the next answer.")

# ---------------------------------------------------------------- Presenter
with tab_presenter:
    st.subheader("Presenter scripts")
    st.write("Upload your PPT or PDF. A short speaking script is written for every slide; "
             "the Presenter window shows the script for the slide you are on.")

    pc1, pc2 = st.columns(2)
    with pc1:
        tones = ["Clear and confident", "Friendly and simple", "Formal", "Technical", "Storytelling"]
        settings["script_tone"] = st.selectbox("Tone", tones,
                                               index=tones.index(settings["script_tone"])
                                               if settings["script_tone"] in tones else 0)
    with pc2:
        settings["script_seconds"] = st.slider("Seconds per slide", 15, 120,
                                               int(settings["script_seconds"]), 5)
    st.caption(f"Script language: **{LANGUAGES[settings['language']]}** (change in Settings)")

    deck_file = st.file_uploader("Upload presentation", type=["pdf", "pptx"])
    if deck_file is not None and st.button("📄 Read slides"):
        with st.spinner("Reading slides..."):
            try:
                slides, note = parse_deck(deck_file.name, deck_file.getvalue(), deck_dir)
                save_deck({"name": deck_file.name, "slides": slides})
                if note:
                    st.warning(note)
                st.success(f"Read {len(slides)} slides.")
            except Exception as e:  # noqa: BLE001
                st.error(f"Could not read the presentation: {e}")

    deck = load_deck()
    if deck and deck.get("slides"):
        slides = deck["slides"]
        st.markdown(f"**{deck['name']}** · {len(slides)} slides")
        only_missing = st.checkbox("Only slides without a script", value=True)
        if st.button("✍️ Write scripts", type="primary"):
            save_settings(settings)
            todo = [s for s in slides if not (only_missing and s["script"])]
            bar = st.progress(0.0, text="Writing scripts...")
            for n, slide in enumerate(todo, 1):
                i = slide["index"]
                try:
                    from core.presenter import write_script
                    slide["script"] = write_script(
                        slide, len(slides), settings,
                        prev_text=slides[i - 1]["text"] if i > 0 else "",
                        next_text=slides[i + 1]["text"] if i + 1 < len(slides) else "",
                    )
                    save_deck(deck)
                except Exception as e:  # noqa: BLE001
                    st.error(f"Slide {i + 1}: {llm.friendly_error(e)}")
                    break
                bar.progress(n / len(todo), text=f"Slide {i + 1} done")
            st.success("Scripts ready. Open the Presenter window from the Launch tab.")

        for slide in slides:
            i = slide["index"]
            with st.expander(f"Slide {i + 1}" + ("" if slide["script"] else "  · no script yet")):
                ic, tc = st.columns([1, 2])
                if slide.get("image") and Path(slide["image"]).exists():
                    ic.image(slide["image"])
                else:
                    ic.text(slide["text"][:600] or "(no text)")
                new_script = tc.text_area("Script", slide["script"], key=f"script_{i}",
                                          height=180)
                if tc.button("Save", key=f"save_{i}"):
                    slide["script"] = new_script
                    save_deck(deck)
                    st.toast(f"Slide {i + 1} saved")

# ---------------------------------------------------------------- Practice
with tab_practice:
    st.subheader("Mock interview practice")
    st.write("Get a question based on your resume, answer it out loud, and get feedback.")
    if st.button("🎲 New question"):
        with st.spinner("Thinking of a question..."):
            try:
                st.session_state["practice_q"] = llm.complete_text(
                    "You are an interviewer. Ask ONE realistic interview question for this "
                    "candidate, mixing behavioral and technical questions over time. Output only "
                    f"the question. Language: {LANGUAGES[settings['language']]}.",
                    [{"role": "user", "content":
                      f"Resume:\n{settings['resume_text'] or '(none)'}\n\n"
                      f"Job:\n{settings['job_description'] or '(none)'}\n\n"
                      f"Avoid repeating: {st.session_state.get('practice_q', '')}"}],
                    task="practice", chosen=settings["practice_model"], effort="low",
                ).strip()
            except Exception as e:  # noqa: BLE001
                st.error(llm.friendly_error(e))

    question = st.session_state.get("practice_q")
    if question:
        st.info(f"**Question:** {question}")
        audio = st.audio_input("Record your answer")
        typed = st.text_area("...or type your answer")
        if st.button("📝 Get feedback"):
            answer = typed.strip()
            try:
                if audio is not None and not answer:
                    from core.transcriber import transcribe
                    with st.spinner("Transcribing..."):
                        answer = transcribe(audio.getvalue(), settings["speech_language"])
                    st.write(f"**You said:** {answer}")
                if not answer:
                    st.warning("Record or type an answer first.")
                else:
                    st.write_stream(llm.stream_text(
                        "You are a supportive interview coach. Score the answer out of 10, then "
                        "give: what was good, what to improve, and a stronger sample answer "
                        "based only on the candidate's real resume. Be concise. "
                        f"Language: {LANGUAGES[settings['language']]}.",
                        [{"role": "user", "content":
                          f"Resume:\n{settings['resume_text'] or '(none)'}\n\n"
                          f"Question: {question}\n\nCandidate's answer: {answer}"}],
                        task="practice", chosen=settings["practice_model"], effort="medium",
                    ))
            except Exception as e:  # noqa: BLE001
                st.error(llm.friendly_error(e))

# ---------------------------------------------------------------- Launch
with tab_launch:
    st.subheader("Floating windows")
    if CLOUD:
        st.warning("The floating windows run only on your own Windows PC "
                   "(`python overlay.py`). This hosted version has setup and practice only.")
    else:
        st.markdown(
            "- **Assistant bar** - 🎙 live listening, 📸 one-click screenshot answers, language "
            "toggle. Stays on top of every window, including full-screen Zoom/Meet/browser.\n"
            "- **Presenter** - shows the script for the current slide; follows your slides "
            "automatically. Hidden from screen share (switch in its window).\n\n"
            "Shortcuts: **Ctrl+Shift+S** screenshot · **Ctrl+Shift+L** listen on/off · "
            "**Ctrl+Shift+P** presenter · **Ctrl+Shift+H** hide/show everything"
        )
        if st.button("🚀 Open floating assistant", type="primary"):
            save_settings(settings)
            pythonw = Path(sys.executable).with_name("pythonw.exe")
            exe = str(pythonw if pythonw.exists() else sys.executable)
            subprocess.Popen([exe, str(ROOT / "overlay.py")], cwd=str(ROOT))
            st.success("Launched - look for the small bar at the top of your screen. Close this browser tab before sharing your screen.")
