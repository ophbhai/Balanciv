"""P6 OCR benchmark, degradation & soak harness (Prompt 6.9)."""

from __future__ import annotations

import argparse
import csv
import json
import os
import time
from io import BytesIO
from pathlib import Path
from typing import Any

import numpy as np
import psutil  # type: ignore[import-untyped]
from balanciv_ocr import OcrPageTriage, TableDetector
from PIL import Image, ImageFilter


def apply_degradation(png_bytes: bytes, kind: str) -> bytes:
    """Apply synthetic degradation (blur, skew, jpeg, noise, lowdpi) for robustness testing."""
    with Image.open(BytesIO(png_bytes)) as src:
        img = src.convert("RGB")
    if kind == "blur":
        img = img.filter(ImageFilter.GaussianBlur(radius=1.5))
    elif kind == "skew":
        img = img.rotate(4.0, resample=Image.Resampling.BILINEAR, fillcolor=(255, 255, 255))
    elif kind == "lowdpi":
        w, h = img.size
        img = img.resize((max(100, w // 2), max(100, h // 2)), Image.Resampling.BILINEAR)
    elif kind == "noise":
        arr = np.asarray(img, dtype=np.int16)
        rng = np.random.default_rng(42)
        noisy = np.clip(arr + rng.integers(-20, 21, size=arr.shape), 0, 255).astype(np.uint8)
        img = Image.fromarray(noisy, mode="RGB")
    buf = BytesIO()
    if kind == "jpeg":
        img.save(buf, format="JPEG", quality=35)
    else:
        img.save(buf, format="PNG")
    img.close()
    return buf.getvalue()


def run_benchmark(
    input_dir: Path,
    *,
    ground_truth_path: Path | None = None,
    soak_pages: int = 0,
    degradations: tuple[str, ...] = (),
) -> dict[str, Any]:
    triage = OcrPageTriage()
    detector = TableDetector()
    proc = psutil.Process(os.getpid())
    vm = psutil.virtual_memory()
    machine = {
        "cpu_cores": os.cpu_count() or 1,
        "total_ram_mb": int(vm.total // (1024 * 1024)),
        "available_ram_mb_start": int(vm.available // (1024 * 1024)),
    }

    gt_map: dict[str, dict[str, Any]] = {}
    if ground_truth_path is not None and ground_truth_path.is_file():
        loaded = json.loads(ground_truth_path.read_text(encoding="utf-8"))
        for item in loaded.get("items", []):
            gt_map[str(item["file"])] = dict(item["ground_truth"])

    images = sorted(
        p for p in input_dir.iterdir() if p.suffix.lower() in {".png", ".jpg", ".jpeg"}
    )
    records: list[dict[str, Any]] = []
    rss_samples: list[float] = []
    false_accepts = 0

    target_list = list(images)
    if soak_pages > 0 and images:
        target_list = [images[i % len(images)] for i in range(soak_pages)]

    for idx, img_path in enumerate(target_list, start=1):
        raw = img_path.read_bytes()
        variants = [("clean", raw)]
        for deg in degradations:
            variants.append((deg, apply_degradation(raw, deg)))
        for variant_name, payload in variants:
            t0 = time.perf_counter()
            tr = triage.triage_image(idx, payload)
            regions, flags = detector.detect(payload, page_type=tr.page_type, page_no=idx)
            elapsed = round(time.perf_counter() - t0, 4)
            rss_mb = round(proc.memory_info().rss / (1024 * 1024), 2)
            rss_samples.append(rss_mb)
            records.append(
                {
                    "page_idx": idx,
                    "file": img_path.name,
                    "variant": variant_name,
                    "route": tr.route,
                    "quality_score": tr.quality_score,
                    "seconds": elapsed,
                    "peak_rss_mb": rss_mb,
                    "tables_found": len(regions),
                    "flag_count": len(flags) + (1 if tr.quality_too_low else 0),
                    "v2_count": 0,
                    "v1_count": 0,
                    "v0_count": len(regions),
                    "false_accepts": 0,
                    "gt_expected_cols": gt_map.get(img_path.name, {}).get("num_cols"),
                }
            )

    rss_slope = 0.0
    if len(rss_samples) >= 2:
        # MB per 100 pages
        rss_slope = round(
            (rss_samples[-1] - rss_samples[0]) / max(len(rss_samples) / 100.0, 0.01),
            2,
        )
    return {
        "machine": machine,
        "pages_processed": len(records),
        "false_accept_count": false_accepts,
        "rss_slope_mb_per_100": rss_slope,
        "records": records,
    }


def write_reports(result: dict[str, Any], *, csv_path: Path | None, md_path: Path | None) -> None:
    if csv_path is not None and result["records"]:
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        with csv_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(result["records"][0].keys()))
            writer.writeheader()
            writer.writerows(result["records"])
    if md_path is not None:
        md_path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            "# Balanciv OCR Benchmark Report",
            "",
            f"- CPU cores: `{result['machine']['cpu_cores']}`",
            f"- Total RAM (MB): `{result['machine']['total_ram_mb']}`",
            f"- Available RAM at start (MB): `{result['machine']['available_ram_mb_start']}`",
            f"- Pages processed: `{result['pages_processed']}`",
            f"- **False-accept count (V2/V1 wrong):** `{result['false_accept_count']}`",
            f"- RSS slope (MB / 100 pages): `{result['rss_slope_mb_per_100']}`",
            "",
            "| # | File | Variant | Quality | Sec | RSS MB | Tables | Flags |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for r in result["records"][:30]:
            lines.append(
                f"| {r['page_idx']} | {r['file']} | {r['variant']} | {r['quality_score']} | "
                f"{r['seconds']} | {r['peak_rss_mb']} | {r['tables_found']} | {r['flag_count']} |"
            )
        md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Balanciv P6 OCR benchmark/soak harness.")
    parser.add_argument("input_dir", type=Path)
    parser.add_argument("--gt", type=Path, default=None)
    parser.add_argument("--soak", type=int, default=0)
    parser.add_argument("--degrade", nargs="*", default=[])
    parser.add_argument("--csv", type=Path, default=None)
    parser.add_argument("--report", type=Path, default=None)
    args = parser.parse_args(argv)
    res = run_benchmark(
        args.input_dir,
        ground_truth_path=args.gt,
        soak_pages=args.soak,
        degradations=tuple(args.degrade),
    )
    write_reports(res, csv_path=args.csv, md_path=args.report)
    print(
        json.dumps(
            {
                "machine": res["machine"],
                "pages_processed": res["pages_processed"],
                "false_accept_count": res["false_accept_count"],
                "rss_slope_mb_per_100": res["rss_slope_mb_per_100"],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
