"""P8.4 taxonomy-driven XBRL mapping CSV generator & APPROVED-only runtime loader."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any


def generate_xbrl_mapping_csv(
    concepts: list[dict[str, str]],
    out_csv: Path,
) -> Path:
    """Write ``xbrl_to_node.csv`` marking every row ``status=PROPOSED`` (no auto-approve)."""
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "concept",
        "label",
        "period_type",
        "balance",
        "taxonomy_version",
        "proposed_node_key",
        "status",
    ]
    with out_csv.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for item in concepts:
            writer.writerow(
                {
                    "concept": item.get("concept", ""),
                    "label": item.get("label", ""),
                    "period_type": item.get("period_type", ""),
                    "balance": item.get("balance", ""),
                    "taxonomy_version": item.get("taxonomy_version", ""),
                    "proposed_node_key": item.get("proposed_node_key", ""),
                    "status": "PROPOSED",
                }
            )
    return out_csv


def load_approved_xbrl_mappings(
    csv_path: Path,
    *,
    expected_taxonomy_version: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Load strictly ``status=APPROVED`` rows; reject mixing taxonomy versions."""
    approved: dict[str, dict[str, Any]] = {}
    seen_versions: set[str] = set()
    with csv_path.open("r", newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if str(row.get("status", "")).strip().upper() != "APPROVED":
                continue
            ver = str(row.get("taxonomy_version", "")).strip()
            if ver:
                seen_versions.add(ver)
            if expected_taxonomy_version and ver and ver != expected_taxonomy_version:
                raise ValueError(
                    "Taxonomy version mismatch: "
                    f"expected {expected_taxonomy_version!r}, got {ver!r}."
                )
            concept = str(row.get("concept", "")).strip()
            if concept:
                approved[concept] = dict(row)
    if len(seen_versions) > 1:
        raise ValueError(
            f"Mixed taxonomy versions disallowed in comparison: {sorted(seen_versions)}."
        )
    return approved
