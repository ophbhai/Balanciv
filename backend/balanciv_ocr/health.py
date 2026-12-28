"""Isolated O0 OCR engine health registry and synthetic golden-crop self-tests."""

from __future__ import annotations

import importlib.metadata
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from balanciv.governor import ProfileName, ResourceGovernor
from balanciv.kernel.ids import sha256_bytes
from balanciv_ocr.manifest import ManifestError, verify_manifest

GOLDEN_CROP_TEXT = "12,345.00"
_SECOND_OPINION_WARNING = (
    "second-opinion engine unavailable: unconstrained material cells will require review"
)


class EngineHealth(BaseModel):
    """Health report for a single local OCR engine."""

    model_config = ConfigDict(frozen=True)

    engine: str
    present: bool
    version: str | None = None
    license_ok: bool
    selftest_ok: bool
    selftest_ms: int = Field(ge=0)
    detail: str
    checked_at: str


class OcrHealthSummary(BaseModel):
    """Aggregate OCR subsystem status exposed via ``GET /api/system/ocr-health``."""

    model_config = ConfigDict(frozen=True)

    status: Literal["OK", "DEGRADED", "UNAVAILABLE"]
    profile: ProfileName
    dual_engine_v2_available: bool
    engines: list[EngineHealth]
    warning: str | None = None


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _digits_only(text: str) -> str:
    return re.sub(r"[^0-9]", "", text)


def render_golden_crop(text: str = GOLDEN_CROP_TEXT) -> Any:
    """Render an in-memory crisp RGB PIL image containing ``text`` for self-testing."""
    from PIL import Image, ImageDraw, ImageFont  # type: ignore[import-untyped]

    image = Image.new("RGB", (360, 96), color=(255, 255, 255))
    draw = ImageDraw.Draw(image)
    font: Any = None
    for candidate in (
        "DejaVuSans-Bold.ttf",
        "DejaVuSans.ttf",
        "C:\\Windows\\Fonts\\arial.ttf",
    ):
        try:
            font = ImageFont.truetype(candidate, 44)
            break
        except OSError:
            continue
    if font is None:
        font = ImageFont.load_default()
    draw.text((28, 22), text, fill=(0, 0, 0), font=font)
    return image


def _default_rapidocr_infer(image: Any, onnx_threads: int) -> str:
    import numpy as np  # type: ignore[import-not-found]
    from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-untyped]

    arr = np.asarray(image)
    kwargs: dict[str, Any] = {
        "det_intra_op_num_threads": onnx_threads,
        "rec_intra_op_num_threads": onnx_threads,
        "cls_intra_op_num_threads": onnx_threads,
    }
    try:
        engine = RapidOCR(**kwargs)
    except TypeError:
        engine = RapidOCR()
    result, _ = engine(arr)
    if not result:
        return ""
    return " ".join(str(item[1]) for item in result if len(item) >= 2)


def probe_rapidocr(
    *,
    manifest_path: str | Path | None = None,
    model_base_dir: str | Path | None = None,
    onnx_threads: int = 2,
    runner: Callable[[Any, int], str] | None = None,
) -> EngineHealth:
    """Verify RapidOCR manifest hashes, commercial approval, and golden-crop recognition."""
    checked_at = _utc_now()
    try:
        version = importlib.metadata.version("rapidocr-onnxruntime")
    except importlib.metadata.PackageNotFoundError:
        return EngineHealth(
            engine="rapidocr",
            present=False,
            version=None,
            license_ok=False,
            selftest_ok=False,
            selftest_ms=0,
            detail="rapidocr-onnxruntime package is not installed.",
            checked_at=checked_at,
        )

    try:
        checks = verify_manifest(
            manifest_path,
            base_dir=model_base_dir,
            name_prefix="rapidocr",
        )
    except ManifestError as exc:
        return EngineHealth(
            engine="rapidocr",
            present=True,
            version=version,
            license_ok=False,
            selftest_ok=False,
            selftest_ms=0,
            detail=f"Manifest validation failed: {exc}",
            checked_at=checked_at,
        )

    if not checks:
        return EngineHealth(
            engine="rapidocr",
            present=True,
            version=version,
            license_ok=False,
            selftest_ok=False,
            selftest_ms=0,
            detail="No RapidOCR entries found in models.lock.json.",
            checked_at=checked_at,
        )

    failed_license = [detail for entry, ok, detail in checks if not ok and not entry.commercial_ok]
    if failed_license:
        return EngineHealth(
            engine="rapidocr",
            present=True,
            version=version,
            license_ok=False,
            selftest_ok=False,
            selftest_ms=0,
            detail="; ".join(failed_license),
            checked_at=checked_at,
        )

    failed_hash = [detail for _entry, ok, detail in checks if not ok]
    if failed_hash:
        return EngineHealth(
            engine="rapidocr",
            present=True,
            version=version,
            license_ok=True,
            selftest_ok=False,
            selftest_ms=0,
            detail="; ".join(failed_hash),
            checked_at=checked_at,
        )

    start = time.perf_counter()
    try:
        image = render_golden_crop(GOLDEN_CROP_TEXT)
        infer = runner if runner is not None else _default_rapidocr_infer
        recognized = infer(image, onnx_threads)
    except (ImportError, OSError, RuntimeError, ValueError, TypeError) as exc:
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        return EngineHealth(
            engine="rapidocr",
            present=True,
            version=version,
            license_ok=True,
            selftest_ok=False,
            selftest_ms=elapsed_ms,
            detail=f"Golden-crop self-test failed: {type(exc).__name__}: {exc}",
            checked_at=checked_at,
        )

    elapsed_ms = int((time.perf_counter() - start) * 1000)
    expected_digits = _digits_only(GOLDEN_CROP_TEXT)
    actual_digits = _digits_only(recognized)
    selftest_ok = expected_digits in actual_digits
    detail = (
        f"Manifest verified ({len(checks)} models); recognized '{recognized}'."
        if selftest_ok
        else f"Golden-crop mismatch: expected '{GOLDEN_CROP_TEXT}', got '{recognized}'."
    )
    return EngineHealth(
        engine="rapidocr",
        present=True,
        version=version,
        license_ok=True,
        selftest_ok=selftest_ok,
        selftest_ms=elapsed_ms,
        detail=detail,
        checked_at=checked_at,
    )


def probe_tesseract(
    *,
    executable_path: str | Path | None = None,
    expected_sha256: str | None = None,
) -> EngineHealth:
    """Probe Tesseract strictly via an explicit absolute path (never blindly trusting ``PATH``)."""
    checked_at = _utc_now()
    configured = executable_path or os.environ.get("BALANCIV_TESSERACT_PATH")
    if not configured:
        return EngineHealth(
            engine="tesseract",
            present=False,
            version=None,
            license_ok=True,
            selftest_ok=False,
            selftest_ms=0,
            detail="Explicit bundled Tesseract executable path is not configured.",
            checked_at=checked_at,
        )

    exe = Path(configured)
    if not exe.is_absolute() or not exe.is_file():
        return EngineHealth(
            engine="tesseract",
            present=False,
            version=None,
            license_ok=True,
            selftest_ok=False,
            selftest_ms=0,
            detail=f"Configured Tesseract executable was not found at absolute path: {exe}",
            checked_at=checked_at,
        )

    if expected_sha256 is not None:
        actual_sha = sha256_bytes(exe.read_bytes())
        if actual_sha != expected_sha256.strip().lower():
            return EngineHealth(
                engine="tesseract",
                present=True,
                version=None,
                license_ok=False,
                selftest_ok=False,
                selftest_ms=0,
                detail="Bundled Tesseract SHA-256 verification failed.",
                checked_at=checked_at,
            )

    start = time.perf_counter()
    try:
        ver_proc = subprocess.run(
            [str(exe), "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        version_line = (ver_proc.stdout or ver_proc.stderr).splitlines()
        version = version_line[0].strip() if version_line else None
        if ver_proc.returncode != 0:
            return EngineHealth(
                engine="tesseract",
                present=True,
                version=version,
                license_ok=True,
                selftest_ok=False,
                selftest_ms=int((time.perf_counter() - start) * 1000),
                detail=f"Tesseract --version exited with code {ver_proc.returncode}.",
                checked_at=checked_at,
            )

        image = render_golden_crop(GOLDEN_CROP_TEXT)
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            image.save(tmp_path)
            ocr_proc = subprocess.run(
                [str(exe), str(tmp_path), "stdout", "--psm", "7"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        finally:
            tmp_path.unlink(missing_ok=True)
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        recognized = ocr_proc.stdout.strip()
        ok = (
            ocr_proc.returncode == 0
            and _digits_only(GOLDEN_CROP_TEXT) in _digits_only(recognized)
        )
        return EngineHealth(
            engine="tesseract",
            present=True,
            version=version,
            license_ok=True,
            selftest_ok=ok,
            selftest_ms=elapsed_ms,
            detail=(
                f"Recognized '{recognized}'."
                if ok
                else f"Golden-crop mismatch: '{recognized}'."
            ),
            checked_at=checked_at,
        )
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return EngineHealth(
            engine="tesseract",
            present=True,
            version=None,
            license_ok=True,
            selftest_ok=False,
            selftest_ms=int((time.perf_counter() - start) * 1000),
            detail=f"Tesseract self-test failed: {type(exc).__name__}: {exc}",
            checked_at=checked_at,
        )


def check_ocr_health(
    governor: ResourceGovernor | None = None,
    *,
    manifest_path: str | Path | None = None,
    model_base_dir: str | Path | None = None,
    tesseract_path: str | Path | None = None,
    tesseract_sha256: str | None = None,
    rapidocr_runner: Callable[[Any, int], str] | None = None,
) -> OcrHealthSummary:
    """Run all isolated O0 engine probes and return an ``OcrHealthSummary``."""
    active_governor = governor if governor is not None else ResourceGovernor()
    _, budget = active_governor.snapshot()
    rapid = probe_rapidocr(
        manifest_path=manifest_path,
        model_base_dir=model_base_dir,
        onnx_threads=budget.onnx_threads,
        runner=rapidocr_runner,
    )
    tess = probe_tesseract(
        executable_path=tesseract_path,
        expected_sha256=tesseract_sha256,
    )
    engines = [rapid, tess]

    if not rapid.present or not rapid.license_ok or not rapid.selftest_ok:
        return OcrHealthSummary(
            status="UNAVAILABLE",
            profile=budget.profile,
            dual_engine_v2_available=False,
            engines=engines,
            warning=f"primary OCR engine unavailable: {rapid.detail}",
        )

    if not tess.present or not tess.license_ok or not tess.selftest_ok:
        return OcrHealthSummary(
            status="DEGRADED",
            profile=budget.profile,
            dual_engine_v2_available=False,
            engines=engines,
            warning=_SECOND_OPINION_WARNING,
        )

    return OcrHealthSummary(
        status="OK",
        profile=budget.profile,
        dual_engine_v2_available=True,
        engines=engines,
        warning=None,
    )
