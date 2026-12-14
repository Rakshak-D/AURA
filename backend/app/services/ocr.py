"""Reading pictures of text, when Tesseract is installed on this computer.

Entirely optional. Tesseract is a separate free program; AURA looks for it,
uses it locally, and says plainly when a document needs it and it is missing.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff")
MOST_PAGES = 100
_DPI = 200
_SECONDS_PER_PAGE = 60
# PDFium may only be used by one thread at a time, in the whole process.
_pdfium = threading.Lock()


class OcrFailed(RuntimeError):
    """The picture could not be read."""


@lru_cache(maxsize=1)
def engine() -> tuple[str, str] | None:
    """The Tesseract program and the languages it should read, or None."""
    from ..config import config

    places = [config.tesseract_path or "", shutil.which("tesseract") or ""]
    places += [
        str(Path(root) / "Tesseract-OCR" / "tesseract.exe")
        for root in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("LOCALAPPDATA", "") + "\\Programs")
        if root
    ]
    program = next((place for place in places if place and Path(place).is_file()), None)
    if program is None:
        return None
    try:
        listed = _run([program, "--list-langs"], b"", 15).decode("utf-8", "replace").split("\n")[1:]
    except OcrFailed:
        return None
    installed = {line.strip() for line in listed} - {"", "osd"}
    wanted = [name for name in config.ocr_languages.split("+") if name in installed]
    return (program, "+".join(wanted or sorted(installed)[:1])) if installed else None


def available() -> bool:
    return engine() is not None


def _run(command: list[str], data: bytes, timeout: float) -> bytes:
    try:
        done = subprocess.run(
            command, input=data, capture_output=True, timeout=timeout, check=False,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise OcrFailed(type(error).__name__) from error
    if done.returncode:
        raise OcrFailed(done.stderr.decode("utf-8", "replace")[:200])
    return done.stdout


def read_image(raw: bytes) -> str:
    """The text in one picture. The picture is handed over in memory and never written to disk."""
    found = engine()
    if found is None:
        raise OcrFailed("Tesseract is not installed")
    program, languages = found
    text = _run([program, "stdin", "stdout", "-l", languages, "--dpi", str(_DPI)], raw, _SECONDS_PER_PAGE)
    return text.decode("utf-8", "replace").replace("\f", "").strip()


def read_pdf_pages(raw: bytes, numbers: Iterable[int]) -> dict[int, str]:
    """The text on the given pages (counted from 1), rendered one by one and read side by side."""
    import pypdfium2

    def picture(number: int) -> bytes:
        with _pdfium:
            page = document[number - 1]
            # A poster-sized page is drawn smaller rather than filling the memory.
            scale = min(_DPI / 72, 4000 / max(page.get_size()))
            bitmap = page.render(scale=scale, grayscale=True)
            pixels = bitmap.to_numpy()
            image = f"P5 {pixels.shape[1]} {pixels.shape[0]} 255\n".encode() + pixels.tobytes()
            bitmap.close()
            page.close()
        return image

    def read(number: int) -> tuple[int, str]:
        try:
            return number, read_image(picture(number))
        except OcrFailed:
            return number, ""

    with _pdfium:
        document = pypdfium2.PdfDocument(raw)
    try:
        with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
            return dict(pool.map(read, numbers))
    finally:
        with _pdfium:
            document.close()
