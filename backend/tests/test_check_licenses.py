"""Unit tests for the permissive commercial licence gate and ``models.lock.json``."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts import check_licenses  # noqa: E402


def test_classify_license_allow_and_deny() -> None:
    for ok in ("MIT", "BSD-3-Clause", "Apache-2.0", "ISC", "PSF-2.0", "HPND", "Zlib", "MPL-2.0"):
        status, _reason = check_licenses.classify_license(ok)
        assert status == "ALLOW", f"{ok}: {status}"

    # Dual licence with a permissive disjunct passes.
    assert check_licenses.classify_license("MIT OR GPL-2.0")[0] == "ALLOW"

    for bad in ("AGPL-3.0", "GPL-3.0-only", "LGPL-2.1", "SSPL-1.0", "OpenRAIL-M", "CC-BY-NC-4.0"):
        status, _reason = check_licenses.classify_license(bad)
        assert status == "DENY", f"{bad}: {status}"


def test_native_dll_and_pdfium_license_checks(tmp_path: Path) -> None:
    sp = tmp_path / "site-packages"
    (sp / "cv2").mkdir(parents=True)
    (sp / "cv2" / "opencv_videoio_ffmpeg510_64.dll").write_bytes(b"MZ")
    flagged = check_licenses.scan_native_dlls(sp)
    assert flagged == ["cv2/opencv_videoio_ffmpeg510_64.dll"]

    ok_before, _ = check_licenses.check_pdfium_licenses(sp)
    assert ok_before is False
    lic_dir = sp / "pypdfium2-5.0.0.dist-info" / "licenses" / "LICENSES"
    lic_dir.mkdir(parents=True)
    (lic_dir / "pdfium.txt").write_text("Apache-2.0", encoding="utf-8")
    ok_after, files = check_licenses.check_pdfium_licenses(sp)
    assert ok_after is True and files


def test_models_lock_matches_installed_rapidocr_sha256() -> None:
    lock_path = _REPO_ROOT / "models.lock.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    sp = _REPO_ROOT / ".venv" / "Lib" / "site-packages"
    assert lock["models"]
    for entry in lock["models"]:
        assert entry["commercial_ok"] is True
        assert entry["licence"] == "Apache-2.0"
        model_file = sp / entry["rel_path"]
        assert model_file.is_file(), f"Missing model: {model_file}"
        assert model_file.stat().st_size == entry["size_bytes"]
        assert hashlib.sha256(model_file.read_bytes()).hexdigest() == entry["sha256"]


def test_cyclonedx_sbom_structure() -> None:
    comps = [
        check_licenses.ComponentInfo("demo", "1.0.0", "pypi", "MIT", "ALLOW"),
    ]
    sbom = check_licenses.build_cyclonedx_sbom(comps)
    assert sbom["bomFormat"] == "CycloneDX"
    assert sbom["specVersion"] == "1.5"
    assert sbom["components"][0]["purl"] == "pkg:pypi/demo@1.0.0"
