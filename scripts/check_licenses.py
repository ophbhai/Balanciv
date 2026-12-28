"""Commercial-safe permissive licence gate, native DLL audit, notices & CycloneDX SBOM."""

from __future__ import annotations

import argparse
import importlib.metadata as importlib_metadata
import json
import re
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ALLOW_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bmit\b", re.IGNORECASE),
    re.compile(r"\bbsd(?:[-\s](?:2|3)(?:[-\s]clause)?)?\b", re.IGNORECASE),
    re.compile(r"\bapache(?:[-\s]?(?:2\.0|2|software))?\b", re.IGNORECASE),
    re.compile(r"\bisc\b", re.IGNORECASE),
    re.compile(r"\bpsf(?:[-\s]?2\.0)?\b|python software foundation", re.IGNORECASE),
    re.compile(r"\bhpnd\b|mit-cmu|historical permission", re.IGNORECASE),
    re.compile(r"\bzlib\b", re.IGNORECASE),
    re.compile(r"\bunlicense\b|\bcc0(?:[-\s]?1\.0)?\b|public domain", re.IGNORECASE),
    re.compile(r"\bmpl(?:[-\s]?2\.0)\b|mozilla public license 2\.0", re.IGNORECASE),
)

DENY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AGPL", re.compile(r"\bagpl\b|affero", re.IGNORECASE)),
    ("GPL", re.compile(r"(?<![al])gpl(?:[-\s]?[123](?:\.\d)?)?\b", re.IGNORECASE)),
    ("LGPL", re.compile(r"\blgpl\b|lesser general public", re.IGNORECASE)),
    ("SSPL", re.compile(r"\bsspl\b|server side public", re.IGNORECASE)),
    ("OPENRAIL-M", re.compile(r"openrail", re.IGNORECASE)),
    ("NON-COMMERCIAL", re.compile(r"\bnon[-\s]?commercial\b|\bcc[-\s]?by[-\s]?nc\b", re.IGNORECASE)),
)

BANNED_PYTHON_PACKAGES = frozenset({"pymupdf", "fitz", "pyxlsb", "pdf2image"})
BANNED_NATIVE_DLL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"opencv_videoio_ffmpeg.*\.dll$", re.IGNORECASE),
    re.compile(r"avcodec.*\.dll$", re.IGNORECASE),
    re.compile(r"avformat.*\.dll$", re.IGNORECASE),
    re.compile(r"gsdll.*\.dll$", re.IGNORECASE),
    re.compile(r"libpoppler.*\.dll$", re.IGNORECASE),
    re.compile(r"mupdf.*\.dll$", re.IGNORECASE),
)

_REQ_NAME_RE = re.compile(r"^\s*([A-Za-z0-9_.\-]+)")
_EXTRA_MARKER_RE = re.compile(r";.*\bextra\s*==", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ComponentInfo:
    name: str
    version: str
    ecosystem: str  # "pypi" | "npm"
    license_expr: str
    status: str  # "ALLOW" | "DENY" | "UNKNOWN"
    reason: str = ""


def classify_license(license_expr: str) -> tuple[str, str]:
    """Classify a licence string against the strict permissive allow/deny baseline."""
    cleaned = " ".join(license_expr.strip().split())
    if not cleaned or cleaned.casefold() in {"unknown", "none"}:
        return "UNKNOWN", "Licence metadata missing"
    # Allow explicit disjunctive OR when at least one disjunct is permissive (e.g. Dual MIT OR GPL).
    if re.search(r"\bOR\b", cleaned):
        parts = [p.strip() for p in re.split(r"\bOR\b", cleaned) if p.strip()]
        for part in parts:
            st, _rsn = classify_license(part)
            if st == "ALLOW":
                return "ALLOW", f"Permissive disjunct: {part}"
    for label, pattern in DENY_PATTERNS:
        if pattern.search(cleaned):
            return "DENY", f"Matched denied licence family: {label}"
    if any(pattern.search(cleaned) for pattern in ALLOW_PATTERNS):
        return "ALLOW", ""
    return "UNKNOWN", f"Unrecognised licence expression: {cleaned}"


def _extract_dist_license(dist: importlib_metadata.Distribution) -> str:
    meta = dist.metadata
    lic_expr = meta.get("License-Expression")
    if lic_expr and lic_expr.strip():
        return lic_expr.strip()
    classifiers = meta.get_all("Classifier") or []
    lic_classifiers = [
        c.split("::", maxsplit=2)[-1].strip()
        for c in classifiers
        if c.startswith("License ::") and "OSI Approved" not in c.split("::")[-1]
    ]
    if lic_classifiers:
        return " / ".join(dict.fromkeys(lic_classifiers))
    lic_field = meta.get("License")
    if lic_field and lic_field.strip() and len(lic_field.strip()) <= 120:
        return lic_field.strip()
    if lic_field and lic_field.strip():
        first_line = lic_field.strip().splitlines()[0].strip()
        return first_line[:120]
    return "UNKNOWN"


def _normalize_pkg_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).casefold()


def parse_baseline_requirements(pyproject_path: Path) -> list[str]:
    """Read ``[project].dependencies`` names from ``pyproject.toml`` without extra deps."""
    import tomllib

    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    raw_deps = data.get("project", {}).get("dependencies", [])
    names: list[str] = []
    for item in raw_deps:
        match = _REQ_NAME_RE.match(str(item))
        if match is not None:
            names.append(_normalize_pkg_name(match.group(1)))
    return names


def scan_python_baseline(pyproject_path: Path) -> tuple[list[ComponentInfo], list[str]]:
    """Walk baseline Python dependencies and their non-extra transitive dependencies."""
    roots = parse_baseline_requirements(pyproject_path)
    issues: list[str] = []
    dist_map: dict[str, importlib_metadata.Distribution] = {}
    for dist in importlib_metadata.distributions():
        name = dist.metadata.get("Name")
        if name:
            dist_map[_normalize_pkg_name(name)] = dist

    seen: set[str] = set()
    queue: deque[str] = deque(roots)
    components: list[ComponentInfo] = []
    while queue:
        pkg = queue.popleft()
        if pkg in seen:
            continue
        seen.add(pkg)
        if pkg in BANNED_PYTHON_PACKAGES:
            issues.append(f"Banned Python package in baseline dependency graph: {pkg}")
        resolved_dist = dist_map.get(pkg)
        if resolved_dist is None:
            continue
        lic = _extract_dist_license(resolved_dist)
        status, reason = classify_license(lic)
        components.append(
            ComponentInfo(
                name=str(resolved_dist.metadata.get("Name", pkg)),
                version=resolved_dist.version,
                ecosystem="pypi",
                license_expr=lic,
                status=status,
                reason=reason,
            )
        )
        if status == "DENY":
            issues.append(f"Denied PyPI licence: {pkg}=={resolved_dist.version} ({lic}) — {reason}")
        for req in resolved_dist.requires or []:
            if _EXTRA_MARKER_RE.search(req):
                continue
            match = _REQ_NAME_RE.match(req)
            if match is not None:
                dep_name = _normalize_pkg_name(match.group(1))
                if dep_name not in seen:
                    queue.append(dep_name)
    return sorted(components, key=lambda c: c.name.casefold()), issues


def scan_native_dlls(site_packages: Path) -> list[str]:
    """Scan installed wheel directories for banned/copyleft native DLLs (e.g. FFmpeg)."""
    flagged: list[str] = []
    if not site_packages.is_dir():
        return flagged
    for dll in site_packages.rglob("*.dll"):
        rel = dll.relative_to(site_packages).as_posix()
        if any(pat.search(dll.name) for pat in BANNED_NATIVE_DLL_PATTERNS):
            flagged.append(rel)
    return sorted(flagged)


def check_pdfium_licenses(site_packages: Path) -> tuple[bool, list[str]]:
    """Confirm PDFium licence texts are bundled inside ``pypdfium2*.dist-info``."""
    found: list[str] = []
    if not site_packages.is_dir():
        return False, found
    for dist_info in site_packages.glob("pypdfium2*.dist-info"):
        for lic_file in dist_info.rglob("*"):
            if lic_file.is_file() and (
                "pdfium" in lic_file.name.casefold()
                or "apache" in lic_file.name.casefold()
                or "bsd" in lic_file.name.casefold()
            ):
                found.append(lic_file.relative_to(site_packages).as_posix())
    return bool(found), sorted(found)


def scan_frontend_licenses(frontend_dir: Path) -> tuple[list[ComponentInfo], list[str]]:
    """Scan ``frontend/package-lock.json`` (or fallback ``package.json``) licences."""
    lock_path = frontend_dir / "package-lock.json"
    pkg_path = frontend_dir / "package.json"
    components: list[ComponentInfo] = []
    issues: list[str] = []
    if lock_path.is_file():
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        packages = lock.get("packages", {})
        if isinstance(packages, dict):
            for key, info in packages.items():
                if not key or not isinstance(info, dict):
                    continue
                name = key.split("node_modules/")[-1]
                version = str(info.get("version", ""))
                lic = str(info.get("license", "UNKNOWN"))
                status, reason = classify_license(lic)
                components.append(
                    ComponentInfo(
                        name=name,
                        version=version,
                        ecosystem="npm",
                        license_expr=lic,
                        status=status,
                        reason=reason,
                    )
                )
                if status == "DENY":
                    issues.append(f"Denied npm licence: {name}@{version} ({lic}) — {reason}")
    elif pkg_path.is_file():
        pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
        for section in ("dependencies", "devDependencies"):
            entries = pkg.get(section, {})
            if isinstance(entries, dict):
                for name, version in entries.items():
                    components.append(
                        ComponentInfo(
                            name=str(name),
                            version=str(version),
                            ecosystem="npm",
                            license_expr="UNKNOWN",
                            status="UNKNOWN",
                            reason="package-lock.json missing",
                        )
                    )
    return sorted(components, key=lambda c: c.name.casefold()), issues


def build_third_party_notices(components: list[ComponentInfo]) -> str:
    lines = [
        "Balanciv — Third-Party Software Notices",
        "=======================================",
        f"Generated: {datetime.now(UTC).isoformat()}",
        "",
    ]
    for comp in components:
        lines.append(f"- [{comp.ecosystem}] {comp.name} {comp.version} — {comp.license_expr}")
    return "\n".join(lines) + "\n"


def build_cyclonedx_sbom(components: list[ComponentInfo]) -> dict[str, Any]:
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {
            "timestamp": datetime.now(UTC).isoformat(),
            "component": {"type": "application", "name": "balanciv", "version": "0.1.0"},
        },
        "components": [
            {
                "type": "library",
                "name": comp.name,
                "version": comp.version,
                "purl": f"pkg:{comp.ecosystem}/{comp.name}@{comp.version}",
                "licenses": [{"expression": comp.license_expr}]
                if comp.license_expr and comp.license_expr != "UNKNOWN"
                else [],
            }
            for comp in components
        ],
    }


def run_license_gate(
    repo_root: Path,
    *,
    site_packages: Path | None = None,
    write_notices: Path | None = None,
    write_sbom: Path | None = None,
    fail_on_dll: bool = True,
) -> dict[str, Any]:
    pyproject = repo_root / "backend" / "pyproject.toml"
    frontend_dir = repo_root / "frontend"
    sp = site_packages or (repo_root / ".venv" / "Lib" / "site-packages")

    py_components, py_issues = scan_python_baseline(pyproject)
    npm_components, npm_issues = scan_frontend_licenses(frontend_dir)
    flagged_dlls = scan_native_dlls(sp)
    pdfium_ok, pdfium_files = check_pdfium_licenses(sp)

    issues = [*py_issues, *npm_issues]
    if not pdfium_ok:
        issues.append("PDFium licence files not found inside pypdfium2*.dist-info.")
    if fail_on_dll and flagged_dlls:
        for rel in flagged_dlls:
            issues.append(f"Flagged native DLL in environment: {rel}")

    all_components = [*py_components, *npm_components]
    if write_notices is not None:
        write_notices.parent.mkdir(parents=True, exist_ok=True)
        write_notices.write_text(build_third_party_notices(all_components), encoding="utf-8")
    if write_sbom is not None:
        write_sbom.parent.mkdir(parents=True, exist_ok=True)
        write_sbom.write_text(
            json.dumps(build_cyclonedx_sbom(all_components), indent=2) + "\n",
            encoding="utf-8",
        )

    return {
        "passed": not issues,
        "python_components": len(py_components),
        "npm_components": len(npm_components),
        "pdfium_licenses_found": len(pdfium_files),
        "flagged_dlls": flagged_dlls,
        "issues": issues,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check commercial-safe permissive licence gate.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--notices", type=Path, default=None)
    parser.add_argument("--sbom", type=Path, default=None)
    parser.add_argument(
        "--allow-legacy-dlls",
        action="store_true",
        help="Report (do not fail on) flagged DLLs from optional legacy extras.",
    )
    args = parser.parse_args(argv)
    report = run_license_gate(
        args.root,
        write_notices=args.notices,
        write_sbom=args.sbom,
        fail_on_dll=not args.allow_legacy_dlls,
    )
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
