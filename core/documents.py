"""Read resumes (PDF/DOCX/TXT) and presentation decks (PDF/PPTX) into text + images."""
import io
import shutil
import subprocess
import tempfile
from pathlib import Path

import pymupdf as fitz
from docx import Document
from pptx import Presentation

from core.config import DECK_DIR


# ---------- Resume ----------

def resume_to_text(filename: str, data: bytes) -> str:
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        with fitz.open(stream=data, filetype="pdf") as pdf:
            return "\n".join(page.get_text() for page in pdf).strip()
    if ext == ".docx":
        doc = Document(io.BytesIO(data))
        lines = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                lines.append(" | ".join(cell.text for cell in row.cells))
        return "\n".join(line for line in lines if line.strip())
    if ext in (".txt", ".md"):
        return data.decode("utf-8", errors="ignore").strip()
    raise ValueError(f"Unsupported resume type: {ext} (use PDF, DOCX or TXT)")


# ---------- Deck ----------

def _render_pdf(pdf_bytes: bytes, out_dir: Path) -> list[dict]:
    """Render each PDF page to a PNG in out_dir and extract its text."""
    slides = []
    with fitz.open(stream=pdf_bytes, filetype="pdf") as pdf:
        for i, page in enumerate(pdf):
            zoom = 1280 / max(page.rect.width, 1)  # ~1280px wide images
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom))
            image_path = out_dir / f"slide_{i + 1:03d}.png"
            pix.save(str(image_path))
            slides.append({
                "index": i,
                "text": page.get_text().strip(),
                "image": str(image_path),
                "script": "",
            })
    return slides


def _pptx_to_pdf_with_powerpoint(pptx_path: Path) -> bytes | None:
    """Use installed Microsoft PowerPoint (via COM) to export a PDF. None if unavailable."""
    try:
        import comtypes.client  # type: ignore
    except ImportError:
        return None
    pdf_path = pptx_path.with_suffix(".pdf")
    powerpoint = None
    try:
        powerpoint = comtypes.client.CreateObject("PowerPoint.Application")
        deck = powerpoint.Presentations.Open(str(pptx_path), WithWindow=False)
        deck.SaveAs(str(pdf_path), 32)  # 32 = ppSaveAsPDF
        deck.Close()
        return pdf_path.read_bytes()
    except Exception:
        return None
    finally:
        if powerpoint is not None:
            try:
                powerpoint.Quit()
            except Exception:
                pass


def _pptx_to_pdf_with_libreoffice(pptx_path: Path) -> bytes | None:
    soffice = shutil.which("soffice") or shutil.which("soffice.exe")
    if not soffice:
        return None
    try:
        subprocess.run(
            [soffice, "--headless", "--convert-to", "pdf", "--outdir", str(pptx_path.parent),
             str(pptx_path)],
            check=True, capture_output=True, timeout=120,
        )
        return pptx_path.with_suffix(".pdf").read_bytes()
    except Exception:
        return None


def _pptx_text(data: bytes) -> list[str]:
    prs = Presentation(io.BytesIO(data))
    texts = []
    for slide in prs.slides:
        parts = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                parts.append(shape.text_frame.text)
            if getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    parts.append(" | ".join(c.text for c in row.cells))
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                parts.append(f"[Speaker notes] {notes}")
        texts.append("\n".join(p for p in parts if p.strip()))
    return texts


def clear_deck_dir(out_dir: Path = DECK_DIR) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for f in out_dir.glob("*"):
        if f.is_file():
            f.unlink()


def parse_deck(filename: str, data: bytes, out_dir: Path = DECK_DIR) -> tuple[list[dict], str]:
    """Return (slides, note). Each slide: {index, text, image|None, script}."""
    clear_deck_dir(out_dir)
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        return _render_pdf(data, out_dir), ""

    if ext == ".pptx":
        texts = _pptx_text(data)
        with tempfile.TemporaryDirectory() as tmp:
            pptx_path = Path(tmp) / "deck.pptx"
            pptx_path.write_bytes(data)
            pdf = _pptx_to_pdf_with_powerpoint(pptx_path) or _pptx_to_pdf_with_libreoffice(pptx_path)
        if pdf:
            slides = _render_pdf(pdf, out_dir)
            for slide, text in zip(slides, texts):  # pptx text (with notes) is richer
                slide["text"] = text or slide["text"]
            return slides, ""
        slides = [{"index": i, "text": t, "image": None, "script": ""} for i, t in enumerate(texts)]
        return slides, (
            "Could not render slide images (PowerPoint/LibreOffice not found), so scripts use "
            "slide text only and automatic slide tracking is off - use the arrow keys or "
            "the ◀ ▶ buttons. Tip: in PowerPoint use File → Save As → PDF and upload the PDF."
        )

    raise ValueError("Upload a .pdf or .pptx file")
