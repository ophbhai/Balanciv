"""Benchmark real peak RSS (MB) and seconds/page for local PDF OCR on 8 GB Windows PCs.

Uses 100% permissive-licensed libraries only:
- ``pypdfium2`` (Apache-2.0 / BSD)
- ``rapidocr-onnxruntime`` (Apache-2.0)
- ``psutil`` (BSD)
- ``numpy`` (BSD)
- ``Pillow`` (HPND)
"""

from __future__ import annotations

import argparse
import gc
import json
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Self

import numpy as np
import psutil  # type: ignore[import-untyped]
import pypdfium2 as pdfium  # type: ignore[import-untyped]
from PIL import Image

_BYTES_PER_MB = 1024 * 1024
_DEFAULT_PAGES = (1, 2, 3, 4, 5)
_DEFAULT_DPI = 200
_SAMPLE_INTERVAL_S = 0.25


def _available_memory_mb() -> float:
    return round(psutil.virtual_memory().available / _BYTES_PER_MB, 2)


def _process_tree_rss_bytes(proc: psutil.Process) -> int:
    total = 0
    try:
        total += proc.memory_info().rss
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return 0
    try:
        children = proc.children(recursive=True)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        children = []
    for child in children:
        try:
            total += child.memory_info().rss
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return total


class RssWatcher:
    """Background daemon thread sampling RSS of the process and all recursive children."""

    def __init__(
        self,
        *,
        pid: int | None = None,
        interval_s: float = _SAMPLE_INTERVAL_S,
    ) -> None:
        self._proc = psutil.Process(pid)
        self._interval_s = interval_s
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.peak_rss_bytes: int = 0
        self.sample_count: int = 0

    def sample_now(self) -> int:
        rss = _process_tree_rss_bytes(self._proc)
        with self._lock:
            self.sample_count += 1
            self.peak_rss_bytes = max(self.peak_rss_bytes, rss)
        return rss

    @property
    def peak_rss_mb(self) -> float:
        with self._lock:
            return round(self.peak_rss_bytes / _BYTES_PER_MB, 2)

    def _run(self) -> None:
        while not self._stop_event.is_set():
            self.sample_now()
            self._stop_event.wait(self._interval_s)

    def start(self) -> None:
        self.sample_now()
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="rss-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        self.sample_now()

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        self.stop()


def parse_pages_arg(raw: str | None) -> list[int]:
    """Parse a comma-separated 1-based page list (defaults to pages 1..5)."""
    if raw is None or not raw.strip():
        return list(_DEFAULT_PAGES)
    pages: list[int] = []
    for token in raw.split(","):
        cleaned = token.strip()
        if not cleaned:
            continue
        try:
            page_num = int(cleaned)
        except ValueError as exc:
            raise ValueError(
                f"Invalid page number {cleaned!r}; expected positive integers."
            ) from exc
        if page_num < 1:
            raise ValueError(f"Page numbers must be >= 1 (got {page_num}).")
        if page_num not in pages:
            pages.append(page_num)
    if not pages:
        raise ValueError("At least one page number must be provided.")
    return pages


def find_tesseract_executable() -> str | None:
    """Probe PATH and standard Windows install locations for ``tesseract.exe``."""
    found = shutil.which("tesseract")
    if found:
        return found
    for candidate in (
        Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
        Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"),
    ):
        if candidate.is_file():
            return str(candidate)
    return None


def _build_rapidocr_engine() -> tuple[Any, dict[str, Any]]:
    from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-untyped]

    preferred_kwargs: dict[str, Any] = {
        "det_intra_op_num_threads": 2,
        "cls_intra_op_num_threads": 2,
        "rec_intra_op_num_threads": 2,
        "intra_op_num_threads": 2,
        "enable_cpu_mem_arena": False,
    }
    applied: dict[str, Any] = {}
    try:
        engine = RapidOCR(**preferred_kwargs)
        applied = dict(preferred_kwargs)
        return engine, applied
    except (TypeError, KeyError, ValueError):
        pass

    # Fallback: apply only thread kwargs if arena flag is rejected by older/newer versions.
    thread_kwargs: dict[str, Any] = {
        "det_intra_op_num_threads": 2,
        "rec_intra_op_num_threads": 2,
    }
    try:
        engine = RapidOCR(**thread_kwargs)
        applied = dict(thread_kwargs)
        return engine, applied
    except (TypeError, KeyError, ValueError):
        return RapidOCR(), applied


def _render_page_rgb(doc: Any, page_num: int, dpi: int) -> np.ndarray[Any, Any]:
    """Render one 1-based PDF page to an RGB numpy array and release PDFium bitmap."""
    page = doc[page_num - 1]
    bitmap = None
    pil_image: Image.Image | None = None
    try:
        bitmap = page.render(scale=dpi / 72.0)
        pil_image = bitmap.to_pil().convert("RGB")
        return np.asarray(pil_image)
    finally:
        if pil_image is not None:
            pil_image.close()
        if bitmap is not None:
            bitmap.close()
        page.close()


def _run_tesseract_pass(
    tesseract_exe: str,
    pdf_path: Path,
    selected_pages: list[int],
    dpi: int,
) -> dict[str, Any]:
    page_timings: list[dict[str, Any]] = []
    doc = pdfium.PdfDocument(str(pdf_path))
    total_start = time.perf_counter()
    try:
        with RssWatcher() as watcher, tempfile.TemporaryDirectory(prefix="balanciv-tess-") as tmp:
            tmp_dir = Path(tmp)
            for page_num in selected_pages:
                t0 = time.perf_counter()
                image_arr = _render_page_rgb(doc, page_num, dpi)
                png_path = tmp_dir / f"page_{page_num}.png"
                pil_img = Image.fromarray(image_arr)
                try:
                    pil_img.save(png_path, format="PNG")
                finally:
                    pil_img.close()
                del image_arr
                proc = subprocess.run(
                    [tesseract_exe, str(png_path), "stdout", "--psm", "6"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                elapsed = round(time.perf_counter() - t0, 3)
                line_count = len([ln for ln in proc.stdout.splitlines() if ln.strip()])
                page_timings.append(
                    {
                        "page": page_num,
                        "seconds": elapsed,
                        "lines": line_count,
                        "returncode": proc.returncode,
                    }
                )
                png_path.unlink(missing_ok=True)
                gc.collect()
            peak_rss = watcher.peak_rss_mb
    finally:
        doc.close()

    total_seconds = round(time.perf_counter() - total_start, 3)
    return {
        "tesseract_available": True,
        "tesseract_executable": tesseract_exe,
        "tesseract_peak_rss_mb": peak_rss,
        "tesseract_seconds": total_seconds,
        "tesseract_pages": page_timings,
    }


def benchmark_pdf(pdf_path: Path, pages: list[int], dpi: int) -> dict[str, Any]:
    """Run the sequential page-by-page RapidOCR benchmark and optional Tesseract pass."""
    if not pdf_path.is_file():
        raise FileNotFoundError(f"PDF file not found: {pdf_path}")
    if dpi <= 0:
        raise ValueError(f"DPI must be positive (got {dpi}).")

    free_mb_before = _available_memory_mb()
    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        total_pages = len(doc)
        selected_pages = [p for p in pages if 1 <= p <= total_pages]
        if not selected_pages:
            raise ValueError(
                f"None of the requested pages {pages} exist in {pdf_path.name} "
                f"({total_pages} page(s))."
            )

        page_results: list[dict[str, Any]] = []
        rapid_start = time.perf_counter()
        with RssWatcher() as watcher:
            engine, applied_opts = _build_rapidocr_engine()
            for page_num in selected_pages:
                t0 = time.perf_counter()
                image = _render_page_rgb(doc, page_num, dpi)
                try:
                    ocr_out, _elapse = engine(image)
                    line_count = len(ocr_out) if ocr_out else 0
                finally:
                    del image
                    gc.collect()
                elapsed = round(time.perf_counter() - t0, 3)
                page_results.append(
                    {
                        "page": page_num,
                        "seconds": elapsed,
                        "lines": line_count,
                    }
                )
            peak_rss_mb = watcher.peak_rss_mb
            sample_count = watcher.sample_count
        rapid_total_s = round(time.perf_counter() - rapid_start, 3)
    finally:
        doc.close()

    free_mb_after = _available_memory_mb()
    avg_s = round(
        sum(float(item["seconds"]) for item in page_results) / len(page_results), 3
    )

    tesseract_exe = find_tesseract_executable()
    if tesseract_exe is not None:
        tesseract_info = _run_tesseract_pass(tesseract_exe, pdf_path, selected_pages, dpi)
    else:
        tesseract_info = {
            "tesseract_available": False,
            "tesseract_peak_rss_mb": None,
            "tesseract_seconds": None,
        }

    return {
        "pdf_path": str(pdf_path),
        "pdf_total_pages": total_pages,
        "pages_benchmarked": selected_pages,
        "dpi": dpi,
        "rapidocr_options": applied_opts,
        "free_mb_before": free_mb_before,
        "free_mb_after": free_mb_after,
        "peak_rss_mb": peak_rss_mb,
        "rss_samples": sample_count,
        "total_seconds": rapid_total_s,
        "avg_seconds_per_page": avg_s,
        "pages": page_results,
        **tesseract_info,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Benchmark local PDF OCR peak RSS and seconds/page (8 GB Windows PC profile)."
    )
    parser.add_argument("pdf_path", type=Path, help="Path to the target PDF file.")
    parser.add_argument(
        "--pages",
        type=str,
        default=None,
        help="Comma-separated 1-based page numbers (default: 1,2,3,4,5).",
    )
    parser.add_argument(
        "--dpi",
        type=int,
        default=_DEFAULT_DPI,
        help="Rendering DPI (default: 200).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Optional output path to write the JSON benchmark summary.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    pages = parse_pages_arg(args.pages)
    result = benchmark_pdf(args.pdf_path, pages, args.dpi)
    payload = json.dumps(result, indent=2)
    print(payload)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
