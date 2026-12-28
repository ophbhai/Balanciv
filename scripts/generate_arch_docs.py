"""F15 Generate architecture docs (state machines, ERD, dependency graph, maps & runbooks)."""

from __future__ import annotations

import argparse
import sqlite3
import tempfile
from pathlib import Path

from balanciv.db.database import Database
from balanciv.db.state_machine import DOCUMENT_TRANSITIONS, WORKSPACE_TRANSITIONS

from scripts.check_architecture import (
    collect_dependency_graph,
    render_dependency_mermaid,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
ARCH_DIR = REPO_ROOT / "docs" / "architecture"


def _render_state_mermaid(title: str, transitions: dict[str, tuple[str, ...]]) -> str:
    lines = [f"## {title}", "", "```mermaid", "stateDiagram-v2"]
    for src, dsts in transitions.items():
        for dst in dsts:
            lines.append(f"    {src} --> {dst}")
    lines.append("```")
    return "\n".join(lines)


def _render_erd() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "erd.db"
        Database(db_path)
        con = sqlite3.connect(str(db_path))
        tables = [
            str(r[0])
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                "ORDER BY name"
            ).fetchall()
        ]
        lines = [
            "# Balanciv Database ERD (Generated from Schema)",
            "",
            "```mermaid",
            "erDiagram",
        ]
        for tbl in tables:
            cols = con.execute(f'PRAGMA table_info("{tbl}")').fetchall()
            lines.append(f"    {tbl} {{")
            for col in cols:
                ctype = str(col[2] or "TEXT").replace(" ", "_")
                cname = str(col[1])
                pk = " PK" if int(col[5]) else ""
                lines.append(f"        {ctype} {cname}{pk}")
            lines.append("    }")
        con.close()
    lines.append("```")
    return "\n".join(lines) + "\n"


def _build_docs() -> dict[str, str]:
    graph = collect_dependency_graph()
    return {
        "master_map.md": (
            "# Balanciv Master Working Map\n\n"
            "```mermaid\nflowchart LR\n"
            '    B0["B0 Trust/Quarantine"] --> B1["B1 Router"]\n'
            '    B1 --> B2["B2 Digital Adapters"]\n'
            '    B1 --> SOCR["S-OCR (O0-O10)"]\n'
            '    B2 --> B3["B3 Grid/Rescue"]\n'
            "    SOCR --> B3\n"
            '    B3 --> B4["B4 Semantic Compiler"]\n'
            '    B4 --> B5["B5 Mapping v2"]\n'
            '    B5 --> B6["B6 Workspace/Stitcher"]\n'
            '    B6 --> B7["B7 Verify Suites"]\n'
            '    B7 --> B8["B8 Exports (Gate)"]\n'
            '    B6 --> B9["B9 Assurance/Sign-off"]\n'
            '    B9 -. opt-in anon .-> B10["B10 Learning Loop"]\n'
            "```\n"
        ),
        "s_ocr_map.md": (
            "# S-OCR Sub-Block Map (O0–O10)\n\n"
            "```mermaid\nflowchart LR\n"
            '    O0["O0 EngineHealth"] --> O1["O1 Triage"]\n'
            '    O1 --> O2["O2 Prepare"]\n'
            '    O2 --> O3["O3 Layout"]\n'
            '    O3 --> O4["O4 Segment"]\n'
            '    O4 --> O5["O5 Dual Engines"]\n'
            '    O5 --> O6["O6 Lattice"]\n'
            '    O6 --> O7["O7 Integer Resolver"]\n'
            '    O7 --> O8["O8 Manual Workbench"]\n'
            '    O7 --> O9["O9 Packager"]\n'
            "```\n"
        ),
        "state_machines.md": (
            "# Document & Workspace State Machines (Generated from Triggers)\n\n"
            + _render_state_mermaid(
                "Document State Machine", dict(DOCUMENT_TRANSITIONS)
            )
            + "\n\n"
            + _render_state_mermaid(
                "Workspace State Machine", dict(WORKSPACE_TRANSITIONS)
            )
            + "\n"
        ),
        "dependency_matrix.md": (
            "# Package Dependency Graph (Generated from AST)\n\n"
            + render_dependency_mermaid(graph)
            + "\n"
        ),
        "erd.md": _render_erd(),
        "block_cards.md": (
            "# Per-Block Cards (I/O, Invariants, Failure Modes, Tests)\n\n"
            "| Block | Inputs | Outputs | Key Invariant | Primary Tests |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| `K` (`kernel`) | Strings/Decimals/bytes | Minor units, hashes, schemas | Zero float, zero I/O | `test_kernel.py`, `test_money.py` |\n"
            "| `B0` (`trust`) | Raw upload bytes | Immutable blob / quarantine | SHA-256 preserved | `test_trust_and_db.py` |\n"
            "| `B1` (`router`) | File bytes/ext | `ParserPlan` | Routes only | `test_p3_digital_ingestion.py` |\n"
            "| `B2` (`extractors`) | `ParserPlan` | `TableBlock[]` | No OCR models | `test_p3_digital_ingestion.py` |\n"
            "| `B3` (`grid`/`rescue`) | `TableBlock[]` | Normalized grid | `K` only | `test_p3_grid_and_rescue.py` |\n"
            "| `B4` (`compiler`) | Grids + `TextLines` | Typed rows + constraints | `OcrClient` only | `test_p4_semantic_compiler.py` |\n"
            "| `S-OCR` (`balanciv_ocr`) | Page images | `OcrResult` + `Resolution` | Strict isolation | `test_p5_ocr_v0.py`, `test_p6_ocr_v1.py`, `test_p7_to_p10.py` |\n"
            "| `B5` (`mapping_v2`) | Ledgers/Tally/XBRL | `MappingProposal` | Conflict -> REVIEW | `test_p7_to_p10.py` |\n"
            "| `B6` (`workspace`) | `PRIMARY` FY slots | `WorkspaceSnapshot` | Boundary hash staleness | `test_p7_to_p10.py` |\n"
            "| `B7` (`verify`) | Postings | `B7CheckResult[]` | Zero AI, proof required | `test_p7_to_p10.py` |\n"
            "| `B8` (`exports_v2`) | Gated snapshot | XLSX/PDF/XBRL | Gate token + SEC-004 | `test_p7_to_p10.py` |\n"
            "| `B9` (`assurance`) | Versions/queries | Signed manifest | SoD + Ed25519 | `test_p7_to_p10.py` |\n"
            "| `B10` (`learning`) | Opt-in corrections | Anon rule proposals | Default OFF, CI-gated | `test_f1_to_f15.py` |\n"
        ),
        "runbooks.md": (
            "# Operational Runbooks\n\n"
            "1. **Support-bundle analysis:** Use `generate_redacted_support_bundle` (`balanciv/privacy/dpdp.py`); inspect `error_codes` & `engine_status` (contains zero financial values).\n"
            "2. **Restoring from backup:** Stop app, copy latest `.backup.db` over DB path, run `run_startup_self_checks` (`PRAGMA integrity_check` + `verify_chain`).\n"
            "3. **Verifying the audit chain:** Call `balanciv.db.audit.verify_chain(con)`; non-`None` return identifies first tampered `seq`.\n"
            "4. **Rotating keys:** Generate new Ed25519 / Fernet keypair, re-encrypt sensitive fields with `FieldEncryptor`, update trusted plugin public keys, keep old public key for historical manifest verification.\n"
            "5. **Adding a connector:** Implement `Connector` + `Adapter` (`can_write_postings=False`), add VCR valid + malformed contract fixtures, pass `Runner.run_contract_tests`, register in `docs/architecture/allowed_edges.yaml`.\n"
            '6. **Adding a framework pack:** Add `ReportingFramework` in `balanciv/frameworks/packs.py` with `status="DRAFT"` until official standard verification completes.\n'
            "7. **Adding a rule pack:** Append `MappingRule` with positive & negative examples in `mapping_v2/alias_resolver.py` and confirm `verify_rule_pack()` returns `[]`.\n"
            "8. **Adding an OCR engine:** Add entry to `models.lock.json` (`commercial_ok=true`), run `.\\.venv\\Scripts\\python.exe -m scripts.license_gate --allow-legacy-dlls --notices THIRD_PARTY_NOTICES.md` (note: invoke via `-m scripts.license_gate`, not bare script path).\n"
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()

    ARCH_DIR.mkdir(parents=True, exist_ok=True)
    docs = _build_docs()
    stale: list[str] = []
    for name, content in docs.items():
        target = ARCH_DIR / name
        if args.check:
            if not target.exists() or target.read_text(encoding="utf-8") != content:
                stale.append(name)
        else:
            target.write_text(content, encoding="utf-8")
    if args.check and stale:
        print(f"STALE architecture docs: {stale}")
        return 1
    print(
        f"Architecture docs {'verified' if args.check else 'generated'}: {len(docs)} files"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
