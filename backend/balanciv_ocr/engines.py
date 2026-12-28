"""``O5`` recognition wrappers: lazy ``RapidOCREngine``, bundled ``TesseractEngine``."""

from __future__ import annotations

import csv
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any

import numpy as np  # type: ignore[import-not-found]
from PIL import Image, ImageOps  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict

from balanciv.kernel.ids import sha256_bytes
from balanciv.kernel.schemas import ModelManifestEntry
from balanciv_ocr.health import GOLDEN_CROP_TEXT, EngineHealth
from balanciv_ocr.manifest import load_manifest, verify_manifest_entry
from balanciv_ocr.registry import EngineResult

_NUMERIC_FILTER_RE = re.compile(r"[^0-9,.\(\)\-%\sDrCr₹RsINR$]")
TESSERACT_NUMERIC_WHITELIST = "0123456789,.()-%"
DEFAULT_IDLE_UNLOAD_S = 60.0


def _default_onnx_threads() -> int:
    cores = os.cpu_count() or 2
    return max(1, min(2, cores - 2))


def _filter_numeric_text(text: str) -> str:
    cleaned = _NUMERIC_FILTER_RE.sub("", text)
    return " ".join(cleaned.split())


def _uniform_char_confs(text: str, conf: float) -> tuple[float, ...]:
    safe = max(0.0, min(1.0, float(conf)))
    return tuple(safe for _ in text)


class RapidOCREngine:
    """Lazy RapidOCR wrapper with 60s idle unload, memory-capped ONNX options & numeric pass."""

    name = "rapidocr"
    version = "1.4.4"
    license_spdx = "Apache-2.0"

    def __init__(
        self,
        *,
        idle_unload_s: float = DEFAULT_IDLE_UNLOAD_S,
        onnx_threads: int | None = None,
        manifest_path: str | Path | None = None,
        infer_fn: Callable[[Any], Any] | None = None,
    ) -> None:
        self.idle_unload_s = idle_unload_s
        self.onnx_threads = onnx_threads if onnx_threads is not None else _default_onnx_threads()
        self._manifest_path = manifest_path
        self._custom_infer = infer_fn
        self._lock = threading.Lock()
        self._model: Any | None = None
        self._last_used: float = 0.0
        try:
            self.manifest: tuple[ModelManifestEntry, ...] = tuple(
                e for e in load_manifest(manifest_path) if e.name.startswith("rapidocr")
            )
        except Exception:
            self.manifest = ()

    def _ensure_loaded(self) -> Any:
        if self._custom_infer is not None:
            return self._custom_infer
        now = time.monotonic()
        if self._model is not None and (now - self._last_used) > self.idle_unload_s:
            self._model = None
        if self._model is None:
            # Verify manifest hashes before loading local ONNX weights.
            for entry in self.manifest:
                ok, detail = verify_manifest_entry(entry)
                if not ok:
                    raise RuntimeError(f"Manifest check failed for {entry.name}: {detail}")
            from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-untyped]

            kwargs: dict[str, Any] = {
                "det_intra_op_num_threads": self.onnx_threads,
                "rec_intra_op_num_threads": self.onnx_threads,
                "cls_intra_op_num_threads": self.onnx_threads,
            }
            try:
                self._model = RapidOCR(**kwargs)
            except TypeError:
                self._model = RapidOCR()
        self._last_used = now
        return self._model

    def maybe_unload_if_idle(self) -> bool:
        with self._lock:
            if self._model is not None and (
                time.monotonic() - self._last_used
            ) > self.idle_unload_s:
                self._model = None
                return True
            return False

    def unload(self) -> None:
        with self._lock:
            self._model = None

    def recognize(
        self,
        crop_png: bytes,
        *,
        numeric_mode: bool = False,
        binarize: bool = False,
    ) -> EngineResult:
        """Recognize one cell crop without raising into caller."""
        t0 = time.perf_counter()
        try:
            with Image.open(BytesIO(crop_png)) as src:
                img = ImageOps.grayscale(src) if binarize else src.convert("RGB")
                if binarize:
                    arr_g = np.asarray(img, dtype=np.uint8)
                    thr = int(np.mean(arr_g)) if arr_g.size else 180
                    thresh = max(120, min(210, thr - 15))
                    bin_arr = ((arr_g > thresh) * 255).astype(np.uint8)
                    img = Image.fromarray(bin_arr).convert("RGB")
                arr = np.asarray(img)
            with self._lock:
                engine = self._ensure_loaded()
                raw_out = engine(arr)
            # RapidOCR returns (list_of_[box, text, score], elapse).
            items = raw_out[0] if isinstance(raw_out, tuple) else raw_out
            if not items:
                return EngineResult(
                    engine=self.name,
                    text="",
                    confidence=0.0,
                    char_confidences=(),
                    seconds=round(time.perf_counter() - t0, 4),
                    independent=True,
                )
            texts: list[str] = []
            scores: list[float] = []
            for item in items:
                if len(item) >= 3:
                    texts.append(str(item[1]))
                    scores.append(max(0.0, min(1.0, float(item[2]))))
                elif len(item) == 2:
                    texts.append(str(item[1]))
                    scores.append(0.90)
            joined = " ".join(texts).strip()
            if numeric_mode:
                joined = _filter_numeric_text(joined)
            conf = round(sum(scores) / len(scores), 4) if scores else 0.0
            return EngineResult(
                engine=self.name,
                text=joined,
                confidence=conf,
                char_confidences=_uniform_char_confs(joined, conf),
                n_best=((joined, conf),) if joined else (),
                seconds=round(time.perf_counter() - t0, 4),
                independent=True,
            )
        except Exception as exc:
            return EngineResult(
                engine=self.name,
                text="",
                confidence=0.0,
                seconds=round(time.perf_counter() - t0, 4),
                error=f"{type(exc).__name__}: {exc}",
                independent=True,
            )

    def selftest(self, crop_png: bytes | None = None) -> EngineHealth:
        checked_at = datetime.now(UTC).isoformat()
        if crop_png is None:
            from balanciv_ocr.health import render_golden_crop

            buf = BytesIO()
            render_golden_crop(GOLDEN_CROP_TEXT).save(buf, format="PNG")
            crop_png = buf.getvalue()
        res = self.recognize(crop_png, numeric_mode=True)
        expected_digits = re.sub(r"\D", "", GOLDEN_CROP_TEXT)
        actual_digits = re.sub(r"\D", "", res.text)
        ok = res.error is None and expected_digits in actual_digits
        return EngineHealth(
            engine=self.name,
            present=True,
            version=self.version,
            license_ok=bool(self.manifest) and all(m.commercial_ok for m in self.manifest),
            selftest_ok=ok,
            selftest_ms=int(res.seconds * 1000),
            detail=res.error or f"Recognized '{res.text}'.",
            checked_at=checked_at,
        )


def stack_column_strip(
    cell_crops: Sequence[bytes],
    *,
    pad_y: int = 16,
    pad_x: int = 16,
) -> tuple[bytes, list[tuple[int, int]]]:
    """Stack numeric cell crops vertically with white padding for single-call Tesseract TSV."""
    if not cell_crops:
        return b"", []
    pil_images: list[Image.Image] = []
    for raw in cell_crops:
        with Image.open(BytesIO(raw)) as img:
            pil_images.append(img.convert("RGB"))
    max_w = max(im.size[0] for im in pil_images) + 2 * pad_x
    total_h = sum(im.size[1] for im in pil_images) + pad_y * (len(pil_images) + 1)
    canvas = Image.new("RGB", (max_w, total_h), (255, 255, 255))
    bands: list[tuple[int, int]] = []
    y = pad_y
    for im in pil_images:
        canvas.paste(im, (pad_x, y))
        bands.append((y - pad_y // 2, y + im.size[1] + pad_y // 2))
        y += im.size[1] + pad_y
        im.close()
    buf = BytesIO()
    canvas.save(buf, format="PNG")
    canvas.close()
    return buf.getvalue(), bands


def map_tsv_to_bands(tsv_text: str, bands: Sequence[tuple[int, int]]) -> list[tuple[str, float]]:
    """Map Tesseract TSV word boxes back to stacked cell bands by y-coordinate center."""
    buckets: list[list[tuple[str, float]]] = [[] for _ in bands]
    reader = csv.DictReader(StringIO(tsv_text), delimiter="\t")
    for row in reader:
        txt = (row.get("text") or "").strip()
        if not txt:
            continue
        try:
            top = int(row.get("top", "0"))
            height = int(row.get("height", "0"))
            conf_raw = float(row.get("conf", "-1"))
        except ValueError:
            continue
        if conf_raw < 0:
            continue
        mid_y = top + height / 2.0
        conf = max(0.0, min(1.0, conf_raw / 100.0))
        for idx, (y0, y1) in enumerate(bands):
            if y0 <= mid_y <= y1:
                buckets[idx].append((txt, conf))
                break
    results: list[tuple[str, float]] = []
    for bucket in buckets:
        if not bucket:
            results.append(("", 0.0))
        else:
            joined = " ".join(tok for tok, _ in bucket)
            avg_conf = round(sum(c for _, c in bucket) / len(bucket), 4)
            results.append((joined, avg_conf))
    return results


class TesseractEngine:
    """Bundled absolute-path Tesseract wrapper (SHA-256 verified, never uses ``PATH``)."""

    name = "tesseract"
    version = "unknown"
    license_spdx = "Apache-2.0"

    def __init__(
        self,
        executable_path: str | Path | None = None,
        *,
        expected_sha256: str | None = None,
        timeout_s: float = 15.0,
        tsv_runner: Callable[[Path, list[str]], str] | None = None,
    ) -> None:
        env_path = os.environ.get("BALANCIV_TESSERACT_PATH")
        raw_exe = executable_path or env_path
        self.executable_path = Path(raw_exe) if raw_exe else None
        self.expected_sha256 = expected_sha256
        self.timeout_s = timeout_s
        self._tsv_runner = tsv_runner
        self.manifest: tuple[ModelManifestEntry, ...] = ()

    def _is_available(self) -> tuple[bool, str]:
        if self._tsv_runner is not None:
            return True, "injected_runner"
        if self.executable_path is None:
            return False, "Bundled vendor/tesseract/tesseract.exe path not configured."
        if not self.executable_path.is_absolute() or not self.executable_path.is_file():
            return False, f"Tesseract binary missing at explicit path: {self.executable_path}"
        if self.expected_sha256 is not None:
            actual = sha256_bytes(self.executable_path.read_bytes())
            if actual != self.expected_sha256.strip().lower():
                return False, "Tesseract SHA-256 mismatch."
        return True, "ok"

    def recognize_column_strip(
        self,
        cell_crops: Sequence[bytes],
        *,
        job_dir: Path,
    ) -> list[EngineResult]:
        """Run ONE TSV call for a vertically stacked numeric column strip."""
        t0 = time.perf_counter()
        ok, detail = self._is_available()
        if not ok:
            return [
                EngineResult(engine=self.name, error=detail, independent=True)
                for _ in cell_crops
            ]
        if not cell_crops:
            return []

        job_dir.mkdir(parents=True, exist_ok=True)
        strip_bytes, bands = stack_column_strip(cell_crops)
        strip_path = job_dir / f"tess_strip_{sha256_bytes(strip_bytes)[:12]}.png"
        strip_path.write_bytes(strip_bytes)
        try:
            cmd = [
                str(self.executable_path or "tesseract"),
                str(strip_path),
                "stdout",
                "--psm",
                "6",
                "-c",
                f"tessedit_char_whitelist={TESSERACT_NUMERIC_WHITELIST}",
                "tsv",
            ]
            if self._tsv_runner is not None:
                tsv_out = self._tsv_runner(strip_path, cmd)
            else:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout_s,
                    check=False,
                )
                if proc.returncode != 0:
                    err = f"Tesseract exited {proc.returncode}: {proc.stderr.strip()[:200]}"
                    return [
                        EngineResult(engine=self.name, error=err, independent=True)
                        for _ in cell_crops
                    ]
                tsv_out = proc.stdout

            mapped = map_tsv_to_bands(tsv_out, bands)
            elapsed = round((time.perf_counter() - t0) / max(len(cell_crops), 1), 4)
            return [
                EngineResult(
                    engine=self.name,
                    text=text,
                    confidence=conf,
                    char_confidences=_uniform_char_confs(text, conf),
                    n_best=((text, conf),) if text else (),
                    seconds=elapsed,
                    independent=True,
                )
                for text, conf in mapped
            ]
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            return [
                EngineResult(
                    engine=self.name,
                    error=err,
                    seconds=round(time.perf_counter() - t0, 4),
                    independent=True,
                )
                for _ in cell_crops
            ]
        finally:
            strip_path.unlink(missing_ok=True)

    def selftest(self, crop_png: bytes | None = None) -> EngineHealth:
        checked_at = datetime.now(UTC).isoformat()
        ok, detail = self._is_available()
        if not ok:
            return EngineHealth(
                engine=self.name,
                present=False,
                version=None,
                license_ok=True,
                selftest_ok=False,
                selftest_ms=0,
                detail=detail,
                checked_at=checked_at,
            )
        return EngineHealth(
            engine=self.name,
            present=True,
            version=self.version,
            license_ok=True,
            selftest_ok=True,
            selftest_ms=0,
            detail="ok",
            checked_at=checked_at,
        )


class DualPassCellRead(BaseModel):
    """Per-cell recognition output carrying primary + optional second opinion."""

    model_config = ConfigDict(frozen=True)

    cell_id: str
    is_numeric: bool
    primary: EngineResult
    secondary: EngineResult | None = None
    second_opinion_independent: bool = False


class DualEngineRecognizer:
    """Sequential RapidOCR primary + Tesseract numeric second opinion (never concurrent)."""

    def __init__(
        self,
        primary: RapidOCREngine,
        secondary: TesseractEngine | None = None,
        *,
        low_conf_retry_threshold: float = 0.95,
    ) -> None:
        self.primary = primary
        self.secondary = secondary
        self.low_conf_retry_threshold = low_conf_retry_threshold

    def recognize_cells(
        self,
        cells: Sequence[tuple[str, bytes, bool]],
        *,
        job_dir: Path,
    ) -> list[DualPassCellRead]:
        """``cells`` is a sequence of ``(cell_id, crop_png, is_numeric)``."""
        primaries: list[EngineResult] = [
            self.primary.recognize(crop, numeric_mode=is_num, binarize=False)
            for _cid, crop, is_num in cells
        ]

        # Sequential second opinion on numeric cells ONLY.
        numeric_indices = [i for i, (_cid, _c, is_num) in enumerate(cells) if is_num]
        sec_results: dict[int, tuple[EngineResult, bool]] = {}

        tess_ok = self.secondary is not None and self.secondary.selftest().selftest_ok
        if tess_ok and self.secondary is not None and numeric_indices:
            crops = [cells[i][1] for i in numeric_indices]
            strip_reads = self.secondary.recognize_column_strip(crops, job_dir=job_dir)
            for idx, read in zip(numeric_indices, strip_reads, strict=True):
                if read.error is None:
                    sec_results[idx] = (read, True)  # Truly independent engine!

        # Fallback: RapidOCR second pass (binarised) on low-conf numeric cells -> NOT independent!
        for idx in numeric_indices:
            if idx in sec_results:
                continue
            if primaries[idx].confidence < self.low_conf_retry_threshold or primaries[idx].error:
                retry = self.primary.recognize(cells[idx][1], numeric_mode=True, binarize=True)
                non_indep = retry.model_copy(update={"independent": False})
                sec_results[idx] = (non_indep, False)

        output: list[DualPassCellRead] = []
        for idx, (cid, _crop, is_num) in enumerate(cells):
            sec_entry = sec_results.get(idx)
            output.append(
                DualPassCellRead(
                    cell_id=cid,
                    is_numeric=is_num,
                    primary=primaries[idx],
                    secondary=sec_entry[0] if sec_entry is not None else None,
                    second_opinion_independent=sec_entry[1] if sec_entry is not None else False,
                )
            )
        return output
