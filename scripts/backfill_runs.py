#!/usr/bin/env python3
"""Fill the run archive (results/runs/<run id>-<attempt>.json) from the gh-pages branch's git history.

scripts/publish.sh only started archiving each run's samples with the History chart. Before that, gh-pages kept
just each runner's latest samples, but every publish is a commit, so each sample is still in the history. A
partial run replaced some benchmarks in a stored sample and recorded it in the sample's "updates", so each
update is split back out as a sample of the run that measured it, holding only the benchmarks it re-ran.

Runs that already have an archive file are left alone, so it's safe to run again. Samples without queue times
get them from the GitHub API, which needs `gh` and a token with actions:read.

Usage: scripts/backfill_runs.py <gh-pages checkout>
"""

import json
import os
import subprocess
import sys
from collections import defaultdict

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "analyze"))
import analyze  # noqa: E402


def git(pages, *args):
    return subprocess.run(["git", "-C", pages, *args], capture_output=True, text=True, check=True).stdout


def blobs(pages):
    """Every distinct JSON file in the branch's history, oldest first."""
    seen = {}
    for commit in git(pages, "rev-list", "--reverse", "HEAD").split():
        for line in git(pages, "ls-tree", "-r", commit).splitlines():
            meta, path = line.split("\t", 1)
            if path.endswith(".json"):
                seen.setdefault(meta.split()[2], path)
    out = subprocess.run(["git", "-C", pages, "cat-file", "--batch"], input=("\n".join(seen) + "\n").encode(),
                         capture_output=True, check=True).stdout
    while out:
        header, _, out = out.partition(b"\n")
        size = int(header.split()[2])
        yield json.loads(out[:size])
        out = out[size + 1:]


def states(pages):
    """Each sample as it was stored after 0, 1, 2... partial runs, preferring a copy that has queue times."""
    found = defaultdict(dict)
    for data in blobs(pages):
        for s in data if isinstance(data, list) else [data]:
            if not isinstance(s, dict) or "benchmarks" not in s:
                continue
            key = (s["github"]["run_id"], s["github"]["run_attempt"], s["spec"].get("label"), s["spec"].get("rep"))
            n = len(s.get("updates", []))
            if n not in found[key] or ("timing" in s and "timing" not in found[key][n]):
                found[key][n] = s
    return found


def observations(found):
    for by_count in found.values():
        first = by_count[min(by_count)]
        replaced = {k for u in first.get("updates", []) for k in u["benchmarks"]}
        base = {k: v for k, v in first.items() if k != "updates"}
        base["benchmarks"] = {k: v for k, v in first["benchmarks"].items() if k not in replaced}
        yield base
        for n, s in sorted(by_count.items()):
            if not n:
                continue
            update = s["updates"][n - 1]
            sample = {k: v for k, v in s.items() if k not in ("updates", "timing")}
            sample.update(github=update["github"], started_at=update["started_at"], only=update["benchmarks"],
                          benchmarks={k: s["benchmarks"][k] for k in update["benchmarks"] if k in s["benchmarks"]})
            yield sample


def main():
    pages = sys.argv[1]
    runs = os.path.join(pages, "results", "runs")
    os.makedirs(runs, exist_ok=True)
    by_run = defaultdict(list)
    for s in observations(states(pages)):
        by_run[(s["github"]["run_id"], s["github"]["run_attempt"])].append(s)
    for (run_id, attempt), samples in sorted(by_run.items()):
        path = os.path.join(runs, f"{run_id}-{attempt}.json")
        if os.path.exists(path):
            continue
        untimed = [s for s in samples if "timing" not in s and "rep" in s["spec"]]
        if untimed:
            try:
                analyze.add_job_timing(untimed)
            except subprocess.CalledProcessError as e:
                print(f"run {run_id}: no queue times: {e.stderr.strip()}")
        samples.sort(key=lambda s: (s["spec"].get("label") or "", s["spec"].get("rep") or 0))
        with open(path, "w") as f:
            json.dump(samples, f, indent=2)
        print(f"run {run_id} attempt {attempt}: {len(samples)} samples")


if __name__ == "__main__":
    main()
