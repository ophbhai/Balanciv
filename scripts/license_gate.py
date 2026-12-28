"""P6 licence gate CLI entrypoint (wraps ``scripts.check_licenses`` with readable summary)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from scripts.check_licenses import run_license_gate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Balanciv P6 permissive licence gate.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument(
        "--notices",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "THIRD_PARTY_NOTICES.md",
    )
    parser.add_argument("--sbom", type=Path, default=None)
    parser.add_argument("--allow-legacy-dlls", action="store_true")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)

    report = run_license_gate(
        args.root,
        write_notices=args.notices,
        write_sbom=args.sbom,
        fail_on_dll=not args.allow_legacy_dlls,
    )
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        status = "PASS" if report["passed"] else "FAIL"
        print(f"Licence Gate: {status}")
        print(f"  Python components : {report['python_components']}")
        print(f"  npm components    : {report['npm_components']}")
        print(f"  PDFium licences   : {report['pdfium_licenses_found']}")
        print(f"  Flagged DLLs      : {report['flagged_dlls'] or 'none'}")
        if report["issues"]:
            print("  Issues:")
            for issue in report["issues"]:
                print(f"    - {issue}")
        if args.notices is not None:
            print(f"  Notices written   : {args.notices}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
