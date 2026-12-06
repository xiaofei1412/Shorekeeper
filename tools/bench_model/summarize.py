"""Summarize one M00 run from its existing private JSONL evidence."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
import math
from pathlib import Path
from statistics import median


def rows(path: Path) -> list:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line]


def percentile(values, fraction):
    return sorted(values)[math.ceil(len(values) * fraction) - 1] if values else None


def nvidia(row, column):
    lines = row.get("nvidia_csv", [])
    if not lines:
        return None
    try:
        return int(lines[0].split(",")[column].strip())
    except (IndexError, ValueError):
        return None


def run_summary(report: Path) -> dict:
    requests = rows(report / "requests.jsonl")
    resources = rows(report / "resources.jsonl")
    checks = rows(report / "checks.jsonl")
    groups = defaultdict(list)
    for record in requests:
        groups[record["group"] or record["scenario"]].append(record)
    grouped = {}
    for group, samples in groups.items():
        first = [s["first_visible_s"] for s in samples if s.get("first_visible_s") is not None]
        exact_256 = [s for s in samples if s["terminal"].get("usage", {}).get("completion_tokens") == 256]
        rate = [value for s in exact_256 if
                (value := (s["terminal"].get("timings") or {}).get("predicted_per_second"))]
        grouped[group] = {
            "by_status": dict(Counter(s["status"] for s in samples)),
            "visible_first_sample_count": len(first),
            "visible_first_p50_s": median(first) if first else None,
            "visible_first_p95_s": percentile(first, 0.95),
            "decode_256_sample_count": len(rate),
            "decode_256_median_tokens_per_s": median(rate) if rate else None,
            "finish_reasons": dict(Counter(s["terminal"].get("finish_reason") or "none" for s in samples)),
        }
    good = [row for row in resources if row.get("available_ram_bytes") is not None]
    spacing = []
    for first, second in zip(resources, resources[1:]):
        a, b = (datetime.fromisoformat(row["utc"]) for row in (first, second))
        spacing.append((b - a).total_seconds())
    return {
        "requests": len(requests), "groups": grouped, "checks": checks,
        "resources": {"samples": len(resources), "successful_samples": len(good),
            "median_spacing_s": median(spacing) if spacing else None,
            "peak_dedicated_nvidia_mib": max((nvidia(row, 0) or 0 for row in good), default=None),
            "min_ram_available_gib": min((row["available_ram_bytes"] / 2 ** 30 for row in good), default=None),
            "peak_model_working_set_gib": max(((row.get("process_working_set_bytes") or 0) / 2 ** 30
                                               for row in good), default=None),
            "peak_model_shared_gpu_mib": max((sum(adapter["SharedUsage"] for adapter in row["model_gpu"])
                                               / 2 ** 20 for row in good), default=None),
            "peak_pages_in_per_s": max((row["pages_in_per_s"] for row in good), default=None),
            "peak_pages_out_per_s": max((row["pages_out_per_s"] for row in good), default=None),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    result = run_summary(args.report)
    output = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    (args.report / "summary.json").write_text(output, encoding="utf-8")
    print(output, end="")


if __name__ == "__main__":
    main()
