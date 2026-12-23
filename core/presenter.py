"""Presenter Mode: write a speaking script per slide, and track which slide is on screen."""
from pathlib import Path

import numpy as np
from PIL import Image

from core import llm
from core.prompts import script_system

THUMB_SIZE = (64, 36)


# ---------- Script writing ----------

def _slide_jpeg(path: str) -> bytes:
    """Smaller JPEG of the slide image (keeps requests well under provider size limits)."""
    import io
    img = Image.open(path).convert("RGB")
    img.thumbnail((1280, 1280))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def write_script(slide: dict, total: int, settings: dict, prev_text: str = "",
                 next_text: str = "") -> str:
    content = []
    if slide.get("image") and Path(slide["image"]).exists():
        content.append(llm.image_block(_slide_jpeg(slide["image"])))
    context = (
        f"This is slide {slide['index'] + 1} of {total}.\n"
        f"<slide_text>\n{slide.get('text') or '(no text - use the image)'}\n</slide_text>"
    )
    if prev_text:
        context += f"\n<previous_slide_text>\n{prev_text[:1500]}\n</previous_slide_text>"
    if next_text:
        context += f"\n<next_slide_text>\n{next_text[:1500]}\n</next_slide_text>"
    content.append({"type": "text", "text": context + "\n\nWrite the script for this slide."})
    return llm.complete_text(
        script_system(settings),
        [{"role": "user", "content": content}],
        task="script",
        chosen=settings["script_model"],
        effort="medium",
    ).strip()


# ---------- Slide tracking ----------

def _normalize(img: Image.Image) -> np.ndarray:
    arr = np.asarray(img.convert("L").resize(THUMB_SIZE), dtype=np.float32).ravel()
    arr -= arr.mean()
    norm = np.linalg.norm(arr)
    return arr / norm if norm else arr


class SlideTracker:
    """Compares a tiny screenshot with every slide image (normalized correlation).
    Works when the slide fills most of the screen (slideshow / full-screen PDF)."""

    def __init__(self, slides: list[dict], threshold: float = 0.80):
        self.threshold = threshold
        self.indices: list[int] = []
        vectors = []
        for slide in slides:
            path = slide.get("image")
            if path and Path(path).exists():
                vectors.append(_normalize(Image.open(path)))
                self.indices.append(slide["index"])
        self.matrix = np.stack(vectors) if vectors else None
        self._candidate: int | None = None
        self._candidate_hits = 0

    @property
    def enabled(self) -> bool:
        return self.matrix is not None

    def match(self, screen: Image.Image) -> int | None:
        """Return the slide index once the same match is seen twice in a row."""
        if self.matrix is None:
            return None
        scores = self.matrix @ _normalize(screen)
        best = int(np.argmax(scores))
        if scores[best] < self.threshold:
            self._candidate, self._candidate_hits = None, 0
            return None
        idx = self.indices[best]
        if idx == self._candidate:
            self._candidate_hits += 1
        else:
            self._candidate, self._candidate_hits = idx, 1
        return idx if self._candidate_hits >= 2 else None
