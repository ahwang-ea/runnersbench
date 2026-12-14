#!/usr/bin/env python3
"""Fill the run archive (results/runs/<run id>-<attempt>.json) for runs from before scripts/publish.sh kept it.

Takes every run that published to gh-pages, from the branch's commit messages, downloads its result and Docker
artifacts, which GitHub keeps for 90 days, and puts them together as the workflow does: the Docker builds
attached to their runner's result, and queue times from the GitHub API. Re-running failed jobs uploads an
artifact again under the same name, and the newest is the one that was published. Runs that already have an
archive file are skipped, and downloads are kept in <download dir>, so it's safe to run again.

Usage: scripts/backfill_runs.py <gh-pages checkout> <download dir>
"""

import glob
import io
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "analyze"))
import analyze  # noqa: E402

REPO = os.environ.get("GITHUB_REPOSITORY", "lockyer-labs/runnersbench")


def gh_api(path, *args):
    return subprocess.run(["gh", "api", path, *args], capture_output=True, check=True).stdout


def published(pages):
    log = subprocess.run(["git", "-C", pages, "log", "--format=%s"], capture_output=True, text=True, check=True).stdout
    return sorted(set(re.findall(r"results from run (\d+)$", log, re.M)))


def download(run_id, dest):
    if os.path.isdir(dest):
        return
    listed = gh_api(f"repos/{REPO}/actions/runs/{run_id}/artifacts?per_page=100", "--paginate", "--jq", ".artifacts[]")
    newest = {}
    for a in map(json.loads, listed.decode().splitlines()):
        if a["name"].startswith(("result-", "docker-")) and a["created_at"] > newest.get(a["name"], {}).get("created_at", ""):
            newest[a["name"]] = a
    partial = dest + ".partial"
    shutil.rmtree(partial, ignore_errors=True)

    def fetch(a):
        zipfile.ZipFile(io.BytesIO(gh_api(f"repos/{REPO}/actions/artifacts/{a['id']}/zip"))).extractall(os.path.join(partial, a["name"]))

    os.makedirs(partial)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(fetch, newest.values()))
    os.rename(partial, dest)


def assemble(path):
    """The run's samples with their Docker builds and queue times, as the workflow's run.json has them."""
    samples = [json.load(open(p)) for p in sorted(glob.glob(os.path.join(path, "result-*", "result.json")))]
    docker = {}
    for name in ("docker-cold.json", "docker.json"):
        for p in glob.glob(os.path.join(path, "docker-*", name)):
            found = json.load(open(p))
            if "slug" in found:
                docker[(found.pop("slug"), found.pop("rep"))] = found
    for s in samples:
        found = docker.get((s["spec"].get("slug"), s["spec"].get("rep")))
        if found:
            s["benchmarks"]["docker"] = found
    untimed = [s for s in samples if "timing" not in s]
    if untimed:
        analyze.add_job_timing(untimed)
    return samples


def main():
    pages, downloads = sys.argv[1:3]
    runs = os.path.join(pages, "results", "runs")
    os.makedirs(runs, exist_ok=True)
    archived = {name.split("-")[0] for name in os.listdir(runs)}
    for run_id in published(pages):
        if run_id in archived:
            continue
        path = os.path.join(downloads, run_id)
        download(run_id, path)
        by_attempt = defaultdict(list)
        for s in assemble(path):
            by_attempt[s["github"]["run_attempt"]].append(s)
        if not by_attempt:
            print(f"run {run_id}: no result artifacts")
        for attempt, samples in sorted(by_attempt.items()):
            samples.sort(key=lambda s: (s["spec"].get("label") or "", s["spec"].get("rep") or 0))
            with open(os.path.join(runs, f"{run_id}-{attempt}.json"), "w") as f:
                json.dump(samples, f, indent=2)
            print(f"run {run_id} attempt {attempt}: {len(samples)} samples")


if __name__ == "__main__":
    main()
