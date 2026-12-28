"""Tests for isolated O0 OCR registry, manifest verification, and EngineHealth probes."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from balanciv.api.app import create_app
from balanciv.governor import ResourceGovernor, SystemMetrics
from balanciv.kernel.ids import sha256_bytes
from balanciv_ocr import (
    GOLDEN_CROP_TEXT,
    OcrHealthSummary,
    check_ocr_health,
    load_manifest,
    probe_rapidocr,
    probe_tesseract,
    verify_manifest,
)

_FORBIDDEN_IMPORTS = (
    "balanciv.mapping",
    "balanciv.taxonomy",
    "balanciv.checks",
    "balanciv.api",
    "balanciv.engine",
)


class _StaticMetrics:
    def __init__(self, metrics: SystemMetrics) -> None:
        self._metrics = metrics

    def read(self) -> SystemMetrics:
        return self._metrics


def test_balanciv_ocr_ast_isolation() -> None:
    pkg_dir = Path(__file__).resolve().parents[1] / "balanciv_ocr"
    py_files = sorted(pkg_dir.glob("*.py"))
    assert py_files
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for forbidden in _FORBIDDEN_IMPORTS:
                        assert not alias.name.startswith(forbidden), (
                            f"{py_file.name} imports forbidden module {alias.name}"
                        )
            elif isinstance(node, ast.ImportFrom) and node.module:
                for forbidden in _FORBIDDEN_IMPORTS:
                    assert not node.module.startswith(forbidden), (
                        f"{py_file.name} imports forbidden module {node.module}"
                    )


def test_real_models_lock_manifest_verifies_on_disk() -> None:
    entries = load_manifest()
    assert len(entries) >= 3
    results = verify_manifest(name_prefix="rapidocr")
    assert results
    for entry, ok, detail in results:
        assert ok is True, f"{entry.name}: {detail}"
        assert entry.commercial_ok is True


def test_manifest_rejects_tampered_hash_and_non_commercial_model(tmp_path: Path) -> None:
    model_file = tmp_path / "dummy.onnx"
    model_bytes = b"authentic-model-weights"
    model_file.write_bytes(model_bytes)
    real_sha = sha256_bytes(model_bytes)

    # Tampered SHA-256 must fail selftest_ok.
    tampered_manifest = tmp_path / "tampered.lock.json"
    tampered_manifest.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "models": [
                    {
                        "name": "rapidocr-dummy",
                        "version": "v1",
                        "rel_path": "dummy.onnx",
                        "sha256": "0" * 64,
                        "size_bytes": len(model_bytes),
                        "licence": "Apache-2.0",
                        "commercial_ok": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    tampered_health = probe_rapidocr(
        manifest_path=tampered_manifest,
        model_base_dir=tmp_path,
        runner=lambda _img, _t: GOLDEN_CROP_TEXT,
    )
    assert tampered_health.selftest_ok is False
    assert "sha-256 mismatch" in tampered_health.detail.lower()

    # Non-commercial model must be rejected with license_ok=False.
    noncomm_manifest = tmp_path / "noncomm.lock.json"
    noncomm_manifest.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "models": [
                    {
                        "name": "rapidocr-noncomm",
                        "version": "v1",
                        "rel_path": "dummy.onnx",
                        "sha256": real_sha,
                        "size_bytes": len(model_bytes),
                        "licence": "AGPL-3.0",
                        "commercial_ok": False,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    noncomm_health = probe_rapidocr(
        manifest_path=noncomm_manifest,
        model_base_dir=tmp_path,
        runner=lambda _img, _t: GOLDEN_CROP_TEXT,
    )
    assert noncomm_health.license_ok is False
    assert noncomm_health.selftest_ok is False
    assert "commercial" in noncomm_health.detail.lower()


def test_tesseract_degrades_gracefully_and_rapidocr_failure_sets_unavailable(
    monkeypatch: Any,
) -> None:
    monkeypatch.delenv("BALANCIV_TESSERACT_PATH", raising=False)
    tess = probe_tesseract()
    assert tess.present is False
    assert tess.selftest_ok is False

    gov = ResourceGovernor(
        metrics_provider=_StaticMetrics(
            SystemMetrics(
                total_ram_mb=8192, available_ram_mb=4096, cpu_cores=8, disk_free_mb=10000
            )
        )
    )
    # RapidOCR healthy, Tesseract absent -> DEGRADED with exact second-opinion warning.
    degraded = check_ocr_health(gov, rapidocr_runner=lambda _img, _t: GOLDEN_CROP_TEXT)
    assert degraded.status == "DEGRADED"
    assert degraded.dual_engine_v2_available is False
    assert degraded.warning == (
        "second-opinion engine unavailable: unconstrained material cells will require review"
    )

    # RapidOCR failure -> UNAVAILABLE.
    def _boom(_img: Any, _t: int) -> str:
        raise RuntimeError("onnx crash")

    unavailable = check_ocr_health(gov, rapidocr_runner=_boom)
    assert unavailable.status == "UNAVAILABLE"
    assert unavailable.dual_engine_v2_available is False


def test_live_rapidocr_golden_crop_selftest_and_api_caching(tmp_path: Path) -> None:
    summary = check_ocr_health()
    rapid = next(e for e in summary.engines if e.engine == "rapidocr")
    assert rapid.present is True
    assert rapid.license_ok is True
    assert rapid.selftest_ok is True, rapid.detail
    assert summary.status in {"OK", "DEGRADED"}

    # Verify /api/system/ocr-health caches and supports ?refresh=true.
    app = create_app(tmp_path / "ocr_api.db")
    cached_stub = OcrHealthSummary(
        status="DEGRADED",
        profile="standard",
        dual_engine_v2_available=False,
        engines=summary.engines,
        warning="cached-check",
    )
    app.state.ocr_health_cache = cached_stub

    with TestClient(app) as client:
        cached_resp = client.get("/api/system/ocr-health")
        assert cached_resp.status_code == 200
        assert cached_resp.json()["warning"] == "cached-check"

        refreshed = client.get("/api/system/ocr-health?refresh=true")
        assert refreshed.status_code == 200
        assert refreshed.json()["warning"] != "cached-check"
        assert refreshed.json()["status"] in {"OK", "DEGRADED"}
