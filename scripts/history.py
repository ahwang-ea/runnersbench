#!/usr/bin/env python3
"""Write the site's history.json: each runner's median per metric from every workflow run, oldest first.

Reads the run archive on gh-pages (results/runs/<run id>-<attempt>.json, one file per workflow run, written by
scripts/publish.sh), which keeps every sample as it was measured. results/v<version> only keeps each runner's
latest samples, and partial runs overwrite benchmarks in place.

Usage: scripts/history.py <providers.json> <runs directory> <history.json>
"""

import json
import os
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "analyze"))
import analyze  # noqa: E402

# The first benchmark version each metric compares from, where a version bump changed how it's measured. The
# rest have been measured the same way since they were added; the Docker builds are already limited to
# Plausible's image by their extractor.
COMPARABLE_FROM = {"cpu_single": 2, "cpu_multi": 2, "cache_save": 3, "cache_restore": 3, "fsync": 4, "download": 4,
                   "memory": 6}


DOCKER_METRICS = {"docker_build", "docker_cached", "ci_job", "ci_cost"}


def comparable(sample, key):
    # Two changes came in without a version bump: the download's CDN warm-up, and --no-cache on the cold Docker
    # build, before which builders that keep layers between jobs could reuse them. Results from then on record
    # the warm-up and the Docker cache setting.
    if key == "download" and analyze.get(sample, "benchmarks", "download", "warmup") is None:
        return False
    if key in DOCKER_METRICS and sample["spec"].get("os") != "macos" and analyze.get(sample, "benchmarks", "docker", "cache") is None:
        return False
    # Homebrew's sysbench doesn't do the work on Apple Silicon; the first Mac results have its numbers.
    if key in ("cpu_single", "cpu_multi") and sample["spec"].get("os") == "macos":
        return False
    return (sample.get("benchmark_version") or 0) >= COMPARABLE_FROM.get(key, 1)


def history(samples, labels):
    by_run = defaultdict(list)
    for s in samples:
        if s["spec"].get("label") in labels:
            by_run[(s["spec"]["label"], s["github"]["repository"], s["github"]["run_id"], s["github"]["run_attempt"])].append(s)
    runners = defaultdict(list)
    for (label, repo, run_id, _), group in by_run.items():
        values = {}
        for key, _, extract, _ in analyze.METRICS:
            found = [v for v in (extract(s) for s in group if comparable(s, key)) if v is not None]
            if found:
                values[key] = statistics.median(found)
        if values:
            runners[label].append({"at": min(s["started_at"] for s in group), "samples": len(group), "values": values,
                                   "url": f"https://github.com/{repo}/actions/runs/{run_id}"})
    for points in runners.values():
        points.sort(key=lambda p: p["at"])
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "runners": dict(sorted(runners.items()))}


def main():
    providers, runs, out = sys.argv[1:4]
    samples = analyze.load([runs])
    analyze.apply_providers(samples, providers)
    with open(providers) as f:
        labels = {r["label"] for r in json.load(f)["runners"] if r["enabled"]}
    with open(out, "w") as f:
        json.dump(history(samples, labels), f, separators=(",", ":"))


if __name__ == "__main__":
    main()
