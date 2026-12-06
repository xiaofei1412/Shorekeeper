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


def timestamp_ms(value):
    return datetime.fromisoformat(value).timestamp() * 1000


def intersect(windows, start, end):
    return [(max(lo, start), min(hi, end)) for lo, hi in windows
            if lo < end and hi > start]


def window_stats(windows, resources, frames):
    sampled = [sample for sample in resources
               if any(lo <= timestamp_ms(sample["utc"]) <= hi for lo, hi in windows)]
    result = {
        "model_overlap_s": sum(hi - lo for lo, hi in windows) / 1000,
        "resource_samples": len(sampled),
        "min_ram_available_gib": min((row["available_ram_bytes"] / 2 ** 30 for row in sampled), default=None),
        "peak_nvidia_used_mib": max((nvidia(row, 0) or 0 for row in sampled), default=None),
    }
    if frames:
        deltas = []
        edge = frames["firstFrameUtcMs"]
        for delta in frames["deltasMs"]:
            if any(lo <= edge and edge + delta <= hi for lo, hi in windows):
                deltas.append(delta)
            edge += delta
        result.update(frame_intervals=len(deltas), frame_interval_p95_ms=percentile(deltas, 0.95),
                      frame_intervals_over_33_4_ms=sum(delta > 33.4 for delta in deltas))
    return result


def concurrency_summary(report, groups, resources):
    voices = {row["scenario"]: row for row in rows(report / "overlap.jsonl")
              if row.get("type") == "tts"}
    result = {}
    for label in ("model-only", "model-tts", "model-avatar", "model-tts-avatar"):
        if label not in groups:
            continue
        windows = [(timestamp_ms(row["generation_started_utc"]), timestamp_ms(row["generation_ended_utc"]))
                   for row in groups[label] if row.get("generation_started_utc")]
        frames_file = report / f"{label}-frames.json"
        frames = json.loads(frames_file.read_text(encoding="utf-8")) if frames_file.is_file() else None
        if frames:
            first = frames["firstFrameUtcMs"]
            windows = intersect(windows, first, first + frames["durationMs"])
        group = {"model_window": window_stats(windows, resources, frames)}
        if voice := voices.get(label):
            group["audio"] = voice
            if voice.get("wav_validated_utc"):
                wav = timestamp_ms(voice["wav_validated_utc"])
                processing = intersect(windows, timestamp_ms(voice["submitted_utc"]), wav)
                group["tts_request_until_wav"] = window_stats(processing, resources, frames)
                if ended := voice.get("playback_call_ended_utc"):
                    playback = intersect(windows, wav, timestamp_ms(ended))
                    group["winsound_observed_window"] = window_stats(playback, resources, frames)
        result[label] = group
    return result


def run_summary(report: Path) -> dict:
    requests = rows(report / "requests.jsonl")
    resources = rows(report / "resources.jsonl")
    checks = rows(report / "checks.jsonl")
    verified_checks = {check["scenario"]: check["status"] for check in checks}
    groups = defaultdict(list)
    for record in requests:
        if record["scenario"] in verified_checks:
            record["status"] = verified_checks[record["scenario"]]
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
    thermal = [fields for row in good if row.get("nvidia_csv")
               and len(fields := row["nvidia_csv"][0].split(",")) >= 9]
    return {
        "requests": len(requests), "request_status": dict(Counter(row["status"] for row in requests)),
        "groups": grouped, "checks": checks,
        "overlap": concurrency_summary(report, groups, good),
        "resources": {"samples": len(resources), "successful_samples": len(good),
            "median_spacing_s": median(spacing) if spacing else None,
            "peak_dedicated_nvidia_mib": max((nvidia(row, 0) or 0 for row in good), default=None),
            "min_ram_available_gib": min((row["available_ram_bytes"] / 2 ** 30 for row in good), default=None),
            "ram_samples_below_3_gib": sum(row["available_ram_bytes"] < 3 * 2 ** 30 for row in good),
            "peak_model_working_set_gib": max(((row.get("process_working_set_bytes") or 0) / 2 ** 30
                                               for row in good), default=None),
            "peak_model_shared_gpu_mib": max((sum(adapter["SharedUsage"] for adapter in row["model_gpu"])
                                               / 2 ** 20 for row in good), default=None),
            "peak_pages_in_per_s": max((row["pages_in_per_s"] for row in good), default=None),
            "peak_pages_out_per_s": max((row["pages_out_per_s"] for row in good), default=None),
            "samples_with_pages_out": sum(bool(row["pages_out_per_s"]) for row in good),
            "peak_pagefile_usage_pct": max((row["pagefile_usage_pct"] or 0 for row in good), default=None),
            "peak_e_read_bytes_per_s": max((row["disk_e_read_bytes_per_s"] for row in good), default=None),
            "peak_gpu_temperature_c": max((nvidia(row, 3) or 0 for row in good), default=None),
            "thermal_flag_samples": len(thermal),
            "thermal_throttle_active_samples": sum(any(flag.strip() == "Active" for flag in fields[6:8])
                                                   for fields in thermal),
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
