"""Floating windows: Assistant bar + Answer box + Presenter notes.

Run:  python overlay.py      (or use the Launch tab in the Streamlit app)
"""
import queue
import sys
import threading

from PyQt6.QtCore import QObject, QPoint, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont, QGuiApplication
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QHBoxLayout, QLabel, QProgressBar, QPushButton, QSizeGrip,
    QTextBrowser, QVBoxLayout, QWidget,
)

from core import llm
from core.config import load_deck, load_settings, update_settings
from core.prompts import live_answer_system, screenshot_system
from core.screen import force_topmost, grab_screen, grab_screen_small, set_exclude_from_capture

LANG_CYCLE = ["en", "hi", "hinglish"]
LANG_LABEL = {"en": "EN", "hi": "हि", "hinglish": "HG"}

STYLE = """
QWidget#panel { background: rgba(22, 24, 30, 235); border: 1px solid #3a3f4b; border-radius: 12px; }
QLabel { color: #e8e8ea; }
QLabel#muted { color: #9aa0aa; font-size: 11px; }
QPushButton { background: #2c313c; color: #f0f0f2; border: none; border-radius: 8px;
              padding: 6px 10px; font-size: 13px; }
QPushButton:hover { background: #3a4150; }
QPushButton:checked { background: #c0392b; }
QPushButton#primary { background: #2d6cdf; }
QPushButton#primary:hover { background: #3b7af0; }
QTextBrowser { background: transparent; color: #f2f2f4; border: none; font-size: 14px; }
QProgressBar { background: #2c313c; border: none; border-radius: 3px; }
QProgressBar::chunk { background: #2ecc71; border-radius: 3px; }
QCheckBox { color: #c9ccd2; font-size: 12px; }
"""


class Bridge(QObject):
    """Thread-safe signals from worker threads to the GUI thread."""
    answer_start = pyqtSignal(int, str, str)   # request id, title, question/subtitle
    answer_chunk = pyqtSignal(int, str)
    answer_done = pyqtSignal(int)
    status = pyqtSignal(str)
    level = pyqtSignal(float)
    hotkey = pyqtSignal(str)
    listening_stopped = pyqtSignal()


class FloatingWindow(QWidget):
    """Frameless, always-on-top, draggable panel."""

    def __init__(self, exclude_from_capture: bool = False):
        super().__init__(None, Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.exclude_from_capture = exclude_from_capture
        self._drag_offset: QPoint | None = None
        self.panel = QWidget(self)
        self.panel.setObjectName("panel")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.panel)

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self.apply_capture_setting()

    def apply_capture_setting(self) -> bool:
        return set_exclude_from_capture(int(self.winId()), self.exclude_from_capture)

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._drag_offset is not None and e.buttons() & Qt.MouseButton.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag_offset)

    def mouseReleaseEvent(self, e):  # noqa: N802
        self._drag_offset = None


# ---------------------------------------------------------------- Answer box

class AnswerBox(FloatingWindow):
    def __init__(self):
        super().__init__(exclude_from_capture=True)
        self.resize(520, 360)
        lay = QVBoxLayout(self.panel)
        lay.setContentsMargins(14, 10, 14, 10)

        head = QHBoxLayout()
        self.title = QLabel("Answer")
        self.title.setStyleSheet("font-weight: 600; font-size: 13px;")
        copy_btn = QPushButton("Copy")
        copy_btn.clicked.connect(self.copy)
        close_btn = QPushButton("✕")
        close_btn.clicked.connect(self.hide)
        head.addWidget(self.title, 1)
        head.addWidget(copy_btn)
        head.addWidget(close_btn)
        lay.addLayout(head)

        self.subtitle = QLabel("")
        self.subtitle.setObjectName("muted")
        self.subtitle.setWordWrap(True)
        lay.addWidget(self.subtitle)

        self.body = QTextBrowser()
        self.body.setOpenExternalLinks(True)
        lay.addWidget(self.body, 1)
        grip_row = QHBoxLayout()
        grip_row.addStretch(1)
        grip_row.addWidget(QSizeGrip(self))
        lay.addLayout(grip_row)

        self.current_id = -1
        self.text = ""

    def start(self, req_id: int, title: str, subtitle: str):
        self.current_id = req_id
        self.text = ""
        self.title.setText(title)
        self.subtitle.setText(subtitle[:300])
        self.body.setMarkdown("_Thinking…_")
        self.show()
        self.raise_()

    def add_chunk(self, req_id: int, chunk: str):
        if req_id != self.current_id:
            return  # an older answer still streaming - ignore it
        self.text += chunk
        bar = self.body.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 20
        self.body.setMarkdown(self.text)
        if at_bottom:
            bar.setValue(bar.maximum())

    def copy(self):
        QGuiApplication.clipboard().setText(self.text)


# ---------------------------------------------------------------- Presenter

class PresenterWindow(FloatingWindow):
    def __init__(self, bridge: Bridge):
        settings = load_settings()
        super().__init__(exclude_from_capture=settings["hide_presenter_from_capture"])
        self.bridge = bridge
        self.resize(560, 330)
        self.font_size = 17
        lay = QVBoxLayout(self.panel)
        lay.setContentsMargins(14, 10, 14, 10)

        head = QHBoxLayout()
        self.slide_label = QLabel("No deck loaded")
        self.slide_label.setStyleSheet("font-weight: 600;")
        prev_btn, next_btn = QPushButton("◀"), QPushButton("▶")
        prev_btn.clicked.connect(lambda: self.go(self.index - 1))
        next_btn.clicked.connect(lambda: self.go(self.index + 1))
        smaller, bigger = QPushButton("A−"), QPushButton("A+")
        smaller.clicked.connect(lambda: self.set_font(self.font_size - 2))
        bigger.clicked.connect(lambda: self.set_font(self.font_size + 2))
        reload_btn = QPushButton("⟳")
        reload_btn.setToolTip("Reload scripts from the main app")
        reload_btn.clicked.connect(self.load)
        close_btn = QPushButton("✕")
        close_btn.clicked.connect(self.hide)
        for w in (prev_btn, next_btn, smaller, bigger, reload_btn, close_btn):
            head.addWidget(w)
        head.insertWidget(0, self.slide_label, 1)
        lay.addLayout(head)

        self.body = QTextBrowser()
        lay.addWidget(self.body, 1)

        foot = QHBoxLayout()
        self.auto_track = QCheckBox("Follow slides automatically")
        self.auto_track.setChecked(True)
        self.hidden_box = QCheckBox("Hidden from screen share")
        self.hidden_box.setChecked(self.exclude_from_capture)
        self.hidden_box.toggled.connect(self.toggle_hidden)
        foot.addWidget(self.auto_track)
        foot.addWidget(self.hidden_box)
        foot.addStretch(1)
        foot.addWidget(QSizeGrip(self))
        lay.addLayout(foot)

        self.slides: list[dict] = []
        self.index = 0
        self.tracker = None
        self.track_timer = QTimer(self)
        self.track_timer.timeout.connect(self.track)
        self.set_font(self.font_size)
        self.load()

    def load(self):
        from core.presenter import SlideTracker
        deck = load_deck()
        self.slides = deck["slides"] if deck else []
        self.tracker = SlideTracker(self.slides) if self.slides else None
        self.auto_track.setEnabled(bool(self.tracker and self.tracker.enabled))
        if self.tracker and not self.tracker.enabled:
            self.auto_track.setChecked(False)
        self.go(min(self.index, max(len(self.slides) - 1, 0)))

    def go(self, index: int):
        if not self.slides:
            self.slide_label.setText("No deck loaded")
            self.body.setPlainText("Upload a PPT/PDF in the main app → Presenter tab, "
                                   "click 'Write scripts', then press ⟳ here.")
            return
        self.index = max(0, min(index, len(self.slides) - 1))
        slide = self.slides[self.index]
        self.slide_label.setText(f"Slide {self.index + 1} / {len(self.slides)}")
        self.body.setPlainText(slide.get("script") or "(No script for this slide yet.)")
        self.body.verticalScrollBar().setValue(0)

    def set_font(self, size: int):
        self.font_size = max(10, min(size, 40))
        self.body.setStyleSheet(f"font-size: {self.font_size}px;")

    def toggle_hidden(self, hidden: bool):
        self.exclude_from_capture = hidden
        ok = self.apply_capture_setting()
        update_settings(hide_presenter_from_capture=hidden)
        if hidden and not ok:
            self.bridge.status.emit("Hiding from capture needs Windows 10 (2004) or newer")

    def track(self):
        if not (self.isVisible() and self.auto_track.isChecked() and self.tracker):
            return
        try:
            idx = self.tracker.match(grab_screen_small())
        except Exception:  # noqa: BLE001
            return
        if idx is not None and idx != self.index:
            self.go(idx)

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self.track_timer.start(1000)

    def hideEvent(self, event):  # noqa: N802
        super().hideEvent(event)
        self.track_timer.stop()


# ---------------------------------------------------------------- Assistant bar

class AssistantBar(FloatingWindow):
    def __init__(self, bridge: Bridge, answer_box: AnswerBox, presenter: PresenterWindow):
        super().__init__(exclude_from_capture=True)
        self.bridge, self.answer_box, self.presenter = bridge, answer_box, presenter
        lay = QHBoxLayout(self.panel)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(6)

        handle = QLabel("🦜")
        handle.setToolTip("Drag to move")
        handle.setStyleSheet("font-size: 16px;")
        lay.addWidget(handle)

        self.listen_btn = QPushButton("🎙 Listen")
        self.listen_btn.setCheckable(True)
        self.listen_btn.toggled.connect(self.toggle_listen)
        lay.addWidget(self.listen_btn)

        self.level = QProgressBar()
        self.level.setRange(0, 100)
        self.level.setTextVisible(False)
        self.level.setFixedSize(40, 6)
        lay.addWidget(self.level)

        shot_btn = QPushButton("📸 Screenshot")
        shot_btn.setObjectName("primary")
        shot_btn.clicked.connect(self.screenshot)
        lay.addWidget(shot_btn)

        self.lang_btn = QPushButton(LANG_LABEL[load_settings()["language"]])
        self.lang_btn.setToolTip("Answer language: English / Hindi / Hinglish")
        self.lang_btn.clicked.connect(self.cycle_language)
        lay.addWidget(self.lang_btn)

        pres_btn = QPushButton("🎤")
        pres_btn.setToolTip("Presenter notes")
        pres_btn.clicked.connect(self.toggle_presenter)
        lay.addWidget(pres_btn)

        ans_btn = QPushButton("💬")
        ans_btn.setToolTip("Show last answer")
        ans_btn.clicked.connect(lambda: (self.answer_box.show(), self.answer_box.raise_()))
        lay.addWidget(ans_btn)

        quit_btn = QPushButton("✕")
        quit_btn.clicked.connect(QApplication.quit)
        lay.addWidget(quit_btn)

        self.status = QLabel("")
        self.status.setObjectName("muted")
        lay.addWidget(self.status)

        self.adjustSize()
        screen = QGuiApplication.primaryScreen().availableGeometry()
        self.move(screen.center().x() - self.width() // 2, screen.top() + 12)

        # Wiring
        bridge.status.connect(self.set_status)
        bridge.level.connect(lambda v: self.level.setValue(int(v * 100)))
        bridge.answer_start.connect(self.on_answer_start)
        bridge.answer_chunk.connect(self.answer_box.add_chunk)
        bridge.answer_done.connect(lambda _id: self.set_status(""))
        bridge.listening_stopped.connect(lambda: self.listen_btn.setChecked(False))
        bridge.hotkey.connect(self.on_hotkey)

        self._req_id = 0
        self._req_lock = threading.Lock()
        self.history: list[tuple[str, str]] = []  # (question, answer) for live mode
        self.listener = None
        self.utterances: queue.Queue = queue.Queue()
        threading.Thread(target=self._utterance_worker, daemon=True).start()

        self.hidden_all = False

    # ----- helpers
    def set_status(self, text: str):
        self.status.setText(text)
        self.adjustSize()

    def next_id(self) -> int:
        with self._req_lock:
            self._req_id += 1
            return self._req_id

    def on_answer_start(self, req_id: int, title: str, subtitle: str):
        self.show()
        self.answer_box.start(req_id, title, subtitle)
        if self.answer_box.property("placed") is None:  # first time: put it under the bar
            self.answer_box.move(self.x(), self.y() + self.height() + 8)
            self.answer_box.setProperty("placed", True)

    def _stream(self, req_id: int, system: str, messages: list, task: str, chosen: str,
                effort: str) -> str:
        text = ""
        try:
            for chunk in llm.stream_text(system, messages, task=task, chosen=chosen,
                                         effort=effort):
                text += chunk
                self.bridge.answer_chunk.emit(req_id, chunk)
        except Exception as e:  # noqa: BLE001
            msg = llm.friendly_error(e)
            self.bridge.answer_chunk.emit(req_id, f"\n\n**{msg}**")
        self.bridge.answer_done.emit(req_id)
        return text

    # ----- screenshot
    def screenshot(self):
        self.set_status("Capturing…")
        for w in (self, self.answer_box):
            w.hide()  # keep our own windows out of the picture (the answer box reopens with the answer)
        QTimer.singleShot(180, self._capture_after_hide)

    def _capture_after_hide(self):
        try:
            image = grab_screen()
        except Exception as e:  # noqa: BLE001
            self.show()
            self.set_status(f"Screenshot failed: {e}")
            return
        self.show()
        req_id = self.next_id()
        settings = load_settings()
        self.bridge.answer_start.emit(req_id, "📸 Screen answer", "Reading your screen…")
        self.set_status("Answering…")
        messages = [{"role": "user", "content": [
            llm.image_block(image),
            {"type": "text", "text": "Answer the question or task shown on my screen."},
        ]}]
        threading.Thread(
            target=self._stream,
            args=(req_id, screenshot_system(settings), messages,
                  "screenshot", settings["screenshot_model"], "medium"),
            daemon=True,
        ).start()

    # ----- live listening
    def toggle_listen(self, on: bool):
        from core.audio import LoopbackListener
        if on:
            settings = load_settings()
            self.listener = LoopbackListener(
                on_utterance=self.utterances.put,
                on_level=self.bridge.level.emit,
                on_error=self._listen_error,
                silence_seconds=float(settings["silence_seconds"]),
            )
            self.listener.start()
            self.listen_btn.setText("⏹ Stop")
            self.set_status("Listening…")
        else:
            if self.listener:
                self.listener.stop()
            self.listen_btn.setText("🎙 Listen")
            self.level.setValue(0)
            self.set_status("")

    def _listen_error(self, msg: str):
        self.bridge.status.emit(msg)
        self.bridge.listening_stopped.emit()

    def _utterance_worker(self):
        from core.transcriber import is_meaningful, transcribe
        while True:
            wav = self.utterances.get()
            settings = load_settings()
            try:
                self.bridge.status.emit("Transcribing…")
                text = transcribe(wav, settings["speech_language"])
            except Exception as e:  # noqa: BLE001
                self.bridge.status.emit(f"Speech-to-text error: {e}")
                continue
            if not is_meaningful(text):
                self.bridge.status.emit("Listening…")
                continue
            req_id = self.next_id()
            self.bridge.answer_start.emit(req_id, "🎙 Heard", text)
            self.bridge.status.emit("Answering…")
            messages = []
            for q, a in self.history[-4:]:
                messages += [{"role": "user", "content": q}, {"role": "assistant", "content": a}]
            messages.append({"role": "user", "content": text})
            answer = self._stream(req_id, live_answer_system(settings), messages,
                                  "live", settings["live_model"], "low")
            if answer:
                self.history.append((text, answer))
            if self.listener and self.listener.running:
                self.bridge.status.emit("Listening…")

    # ----- other buttons
    def cycle_language(self):
        current = load_settings()["language"]
        new = LANG_CYCLE[(LANG_CYCLE.index(current) + 1) % len(LANG_CYCLE)]
        update_settings(language=new)
        self.lang_btn.setText(LANG_LABEL[new])
        self.set_status({"en": "English", "hi": "Hindi", "hinglish": "Hinglish"}[new])

    def toggle_presenter(self):
        if self.presenter.isVisible():
            self.presenter.hide()
        else:
            self.presenter.load()
            if self.presenter.property("placed") is None:
                screen = QGuiApplication.primaryScreen().availableGeometry()
                self.presenter.move(screen.right() - self.presenter.width() - 20,
                                    screen.bottom() - self.presenter.height() - 20)
                self.presenter.setProperty("placed", True)
            self.presenter.show()

    def toggle_all(self):
        windows = (self, self.answer_box, self.presenter)
        if not self.hidden_all:
            self._visible_before = {w: w.isVisible() for w in windows}
            for w in windows:
                w.hide()
        else:
            for w, was in self._visible_before.items():
                if was:
                    w.show()
        self.hidden_all = not self.hidden_all

    def on_hotkey(self, name: str):
        if name == "shot":
            self.screenshot()
        elif name == "listen":
            self.listen_btn.toggle()
        elif name == "presenter":
            self.toggle_presenter()
        elif name == "hide":
            self.toggle_all()
        elif name == "next" and self.presenter.isVisible():
            self.presenter.go(self.presenter.index + 1)
        elif name == "prev" and self.presenter.isVisible():
            self.presenter.go(self.presenter.index - 1)


def register_hotkeys(bridge: Bridge) -> None:
    try:
        import keyboard
    except ImportError:
        return
    combos = {
        "ctrl+shift+s": "shot",
        "ctrl+shift+l": "listen",
        "ctrl+shift+p": "presenter",
        "ctrl+shift+h": "hide",
    }
    try:
        for combo, name in combos.items():
            keyboard.add_hotkey(combo, lambda n=name: bridge.hotkey.emit(n))
        # Slide keys (only acted on while the Presenter window is open)
        for key in ("right", "page down"):
            keyboard.on_press_key(key, lambda _e: bridge.hotkey.emit("next"))
        for key in ("left", "page up"):
            keyboard.on_press_key(key, lambda _e: bridge.hotkey.emit("prev"))
    except Exception as e:  # noqa: BLE001
        bridge.status.emit(f"Hotkeys unavailable: {e}")


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    font = QFont()
    font.setFamilies(["Segoe UI", "Nirmala UI"])  # Nirmala UI renders Hindi
    font.setPointSize(10)
    app.setFont(font)
    app.setStyleSheet(STYLE)

    bridge = Bridge()
    answer_box = AnswerBox()
    presenter = PresenterWindow(bridge)
    bar = AssistantBar(bridge, answer_box, presenter)
    bar.show()
    register_hotkeys(bridge)

    # Keep every visible window on top, even over full-screen apps.
    topmost = QTimer()
    topmost.timeout.connect(lambda: [force_topmost(int(w.winId()))
                                     for w in (bar, answer_box, presenter) if w.isVisible()])
    topmost.start(1500)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
