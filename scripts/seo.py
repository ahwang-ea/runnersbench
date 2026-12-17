#!/usr/bin/env python3
"""Write crawlable text into the built site from its data.json.

The page renders its tables with JavaScript, which most AI crawlers don't run, so this fills index.html with an
intro naming the providers, a static results table, answers to common questions from the latest results, and
matching JSON-LD, and writes llms.txt, robots.txt and sitemap.xml.

Usage: scripts/seo.py <site directory containing data.json and index.html>
"""

import json
import os
import re
import sys
from datetime import datetime
from html import escape

URL = "https://runnersbench.com/"
REPO = "https://github.com/lockyer-labs/runnersbench"
PLATFORMS = [("x64", "Linux x64"), ("arm64", "Linux arm64"), ("macos", "macOS")]
PAGES = ["about", "contact", "privacy"]


def join(items):
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def ranked(runners, key):
    return sorted((r for r in runners if r["medians"].get(key) is not None), key=lambda r: r["medians"][key])


def ratio(x):
    return f"{x:.1f}×" if x < 10 else f"{x:.0f}×"


def by_platform(data):
    for key, label in PLATFORMS:
        runners = [r for r in data["runners"] if r["platform"] == key]
        if runners:
            yield label, runners


def questions(data):
    names = sorted({r["provider_name"] for r in data["runners"]})
    updated = datetime.fromisoformat(data["generated_at"]).strftime("%-d %B %Y")

    fastest, cheapest, covered = [], [], []
    for label, runners in by_platform(data):
        order = ranked(runners, "ci_job")
        if order:
            runner_up = join(f"{r['provider_name']} ({r['medians']['ci_job']:.0f} s)" for r in order[1:3]) if order[1:] else ""
            fastest.append(f"On {label}, {order[0]['provider_name']} had the fastest CI total, "
                           f"{order[0]['medians']['ci_job']:.0f} s" + (f", ahead of {runner_up}." if runner_up else "."))
        order = ranked(runners, "ci_cost")
        plain = [r for r in order if not r.get("pricing_caveat")]
        if plain:
            cheapest.append(f"On {label}, {plain[0]['provider_name']} was the cheapest pay-as-you-go runner at "
                            f"${plain[0]['medians']['ci_cost']:.4f} for the CI total, against "
                            f"${order[-1]['medians']['ci_cost']:.4f} for {order[-1]['provider_name']}.")
            if order[0] is not plain[0]:
                cheapest.append(f"{order[0]['provider_name']}'s compute cost was lower, at "
                                f"${order[0]['medians']['ci_cost']:.4f}, but extra costs apply: {order[0]['pricing_caveat']}")
        covered.append(f"{label}: {join(sorted({r['provider_name'] for r in runners}))}.")
    platforms = dict(by_platform(data))
    per_minute = sorted({r["provider_name"] for r in data["runners"] if (r.get("billing") or "").startswith("per minute")})

    qa = [
        ("Which GitHub Actions runner is the fastest?",
         " ".join(fastest) + " The CI total is a CI job (a Redis build with make -j, PostHog's lint and ty type check, and Zod's test suite run back to back) plus a cold and a cached Plausible Docker build; Macs skip the type check, which needs more memory than the smallest Macs have, and Docker. Times are the median of three runs."),
        ("Which GitHub Actions runner is the cheapest?",
         " ".join(cheapest) + " Costs use each provider's list price and how it rounds a job's duration; providers that need a plan or charge other fees are listed but not ranked cheapest."),
        ("Which runner providers are compared?", " ".join(covered)
         + " Linux runners are each provider's 4 vCPU size on Ubuntu 24.04; Macs are each provider's smallest Apple Silicon size on macOS 26."),
        ("How are the runners benchmarked?",
         "Every runner runs the same script at the same moment, three times: sysbench CPU and memory tests after a warm-up, "
         "fio sequential, 4k random and fsync disk tests, a 10-second sustained download test, package installs, a 1 GB actions/cache save and restore, a cold and a cached build of Plausible's Docker image, a Redis build, PostHog's lint and type check, and Zod's tests. "
         "Queue time comes from the GitHub API. The site shows each metric's median and the spread across runs."),
    ]
    if per_minute:
        qa.append(("Why do some runners cost more for short jobs?",
                   f"{join(per_minute)} bill by the minute, rounding every job up, so a 25-second job is charged as a full minute. "
                   "Per-second providers charge only for the time used, which makes a large difference for short jobs."))

    against = []
    for label, runners in platforms.items():
        github = next((r for r in runners if r["provider"] == "github" and r["medians"]["ci_job"]), None)
        if not github:
            continue
        # Within 5% counts as the same, as on the site's Compare section.
        speedup = {r["label"]: github["medians"]["ci_job"] / r["medians"]["ci_job"] for r in ranked(runners, "ci_job") if r is not github}
        others = [r for r in ranked(runners, "ci_job") if r is not github]
        faster = [r for r in others if speedup[r["label"]] >= 1.05]
        same = [r for r in others if 1 / 1.05 < speedup[r["label"]] < 1.05]
        slower = [r for r in others if speedup[r["label"]] <= 1 / 1.05]
        text = f"On {label}, GitHub's {github['label']} took {github['medians']['ci_job']:.0f} s. "
        if faster:
            text += "Faster: " + join(f"{r['provider_name']} {ratio(github['medians']['ci_job'] / r['medians']['ci_job'])}" for r in faster) + "."
        if same:
            text += " About the same: " + join(r["provider_name"] for r in same) + "."
        if slower:
            text += " Slower: " + join(r["provider_name"] for r in slower) + "."
        against.append(text)
    if against:
        qa.append(("Which runners are faster than GitHub's own runners?",
                   " ".join(against) + " Each figure is how many times faster the runner ran the CI total than GitHub's runner on the same platform."))

    x64 = next((r for r in platforms.get("Linux x64", []) if r["provider"] == "github"), None)
    arm = next((r for r in platforms.get("Linux arm64", []) if r["provider"] == "github"), None)
    if x64 and arm and x64["medians"]["ci_job"] and arm["medians"]["ci_job"]:
        t_x, t_a = x64["medians"]["ci_job"], arm["medians"]["ci_job"]
        verdict = (f"Yes: ubuntu-24.04-arm ran the CI total in {t_a:.0f} s against {t_x:.0f} s on ubuntu-24.04, {ratio(t_x / t_a)} as fast." if t_a < t_x
                   else f"No: ubuntu-24.04-arm ran the CI total in {t_a:.0f} s against {t_x:.0f} s on ubuntu-24.04.")
        detail = " ".join(f"{m}: {arm['medians'][k]:.1f} s on arm64, {x64['medians'][k]:.1f} s on x64."
                          for k, m in [("zod_test", "Zod's tests"), ("posthog_lint", "PostHog's lint"), ("redis_build", "The Redis build")]
                          if arm["medians"].get(k) and x64["medians"].get(k))
        qa.append(("Is GitHub's arm64 runner faster than its x64 runner?",
                   f"{verdict} {detail} Both are GitHub's standard 4 vCPU Linux runners on Ubuntu 24.04."))

    macs = platforms.get("macOS", [])
    fast, cheap = ranked(macs, "ci_job"), [r for r in ranked(macs, "ci_cost") if not r.get("pricing_caveat")]
    if fast and cheap:
        github = next((r for r in macs if r["provider"] == "github"), None)
        speed = f"in {fast[0]['medians']['ci_job']:.0f} s"
        price = f"${cheap[0]['medians']['ci_cost']:.4f} for the CI total"
        text = (f"{fast[0]['provider_name']} was both the fastest Mac, running the CI total {speed}, and the cheapest pay-as-you-go one, at {price}."
                if fast[0] is cheap[0] else
                f"{fast[0]['provider_name']} had the fastest CI total on macOS, {speed}, and {cheap[0]['provider_name']} was the cheapest pay-as-you-go Mac at {price}.")
        if github and github["medians"]["ci_job"]:
            text += (f" GitHub's macos-26 took {github['medians']['ci_job']:.0f} s and ${github['medians']['ci_cost']:.4f}.")
        qa.append(("What is the fastest and cheapest macOS runner for GitHub Actions?",
                   text + " Each Mac is the provider's smallest Apple Silicon size on macOS 26."))

    docker = []
    for label, runners in platforms.items():
        order, cached = ranked(runners, "docker_build"), ranked(runners, "docker_cached")
        if order:
            text = f"On {label}, {order[0]['provider_name']} built it fastest, in {order[0]['medians']['docker_build']:.0f} s"
            if order[1:]:
                text += ", ahead of " + join(f"{r['provider_name']} ({r['medians']['docker_build']:.0f} s)" for r in order[1:3])
            if cached:
                text += f", and {cached[0]['provider_name']} rebuilt it fastest from cache, in {cached[0]['medians']['docker_cached']:.0f} s"
            docker.append(text + ".")
    if docker:
        qa.append(("Which GitHub Actions runner builds Docker images fastest?",
                   "The Docker test builds Plausible Analytics' production image, an Elixir release with npm-built assets, from scratch with buildx, "
                   "then rebuilds it after a source change on a fresh runner, using each provider's own Docker layer cache where it has one. "
                   + " ".join(docker)))

    queue = []
    for label, runners in platforms.items():
        order = ranked(runners, "queue")
        if order:
            queue.append(f"On {label}, " + join(f"{r['provider_name']} ({r['medians']['queue']:.0f} s)" for r in order[:3]) + " started jobs soonest.")
    if queue:
        qa.append(("Which GitHub Actions runner starts jobs fastest?",
                   " ".join(queue) + " Queue time is from the job being created to a runner picking it up, from the GitHub API."))

    qa.append(("How often are the results updated?",
               f"The benchmark runs daily on GitHub Actions and the code is open source. These results were updated on {updated}, "
               f"covering {len(names)} providers."))
    return names, qa


# The hardware tests are left out, as on the site's headlines: they're synthetic, and the workloads are what matter.
SKIP_GROUPS = {"Hardware tests"}


def value(r, metric):
    v = r["medians"].get(metric["key"])
    if v is None:
        return "–"
    if metric["label"].startswith("$"):
        return f"${v:.4f}" + ("*" if r.get("pricing_caveat") else "")
    return f"{v:,.0f}" if abs(v) >= 100 else f"{v:.1f}"


def result_rows(data, runners):
    """Header and one row per runner, fastest CI total first."""
    metrics = [m for m in data["metrics"] if m["group"] not in SKIP_GROUPS]
    order = sorted(runners, key=lambda r: (r["medians"].get("ci_job") is None, r["medians"].get("ci_job") or 0))
    header = ["Provider", "Runner label", "$ per minute", "Billing"] + [m["label"] for m in metrics]
    rows = [[r["provider_name"], r["label"], f"${r['price_per_minute']}" if r.get("price_per_minute") is not None else "–",
             r.get("billing") or "–"] + [value(r, m) for m in metrics] for r in order]
    return header, rows, order


def caveats(runners):
    return [f"{r['provider_name']}: {r['pricing_caveat']}" for r in runners if r.get("pricing_caveat")]


def results_html(data):
    parts = ['<div id="static-results" class="static-results">',
             "        <p>Median of three runs per runner, fastest CI total first. Times are in seconds; lower is better except download speed.</p>"]
    for label, runners in by_platform(data):
        header, rows, order = result_rows(data, runners)
        parts.append(f"        <h3>{escape(label)}</h3>")
        parts.append('        <div class="scroll"><table>')
        parts.append("          <thead><tr>" + "".join(f"<th>{escape(h)}</th>" for h in header) + "</tr></thead>")
        cells = [[f'<a href="{escape(r["website"])}" rel="nofollow">{escape(row[0])}</a>' if r.get("website") else escape(row[0])]
                 + [escape(c) for c in row[1:]] for r, row in zip(order, rows)]
        parts.append("          <tbody>" + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in cells) + "</tbody>")
        parts.append("        </table></div>")
        notes = caveats(runners)
        if notes:
            parts.append(f'        <p class="caption">* Compute cost only. {escape(" ".join(notes))}</p>')
    parts.append("      </div>")
    return "\n".join(parts)


def llms_txt(data, names, qa):
    updated = datetime.fromisoformat(data["generated_at"]).strftime("%-d %B %Y")
    out = ["# runnersbench", "",
           f"> Independent, open-source benchmarks of {len(names)} GitHub Actions runner providers ({join(names)}), "
           "run side by side on 4 vCPU Linux x64 and arm64 runners and each provider's smallest Apple Silicon Mac. "
           f"Results are refreshed daily; these were updated on {updated}.", "",
           "The headline workload is the CI total: a CI job of a Redis build with make -j, PostHog's lint (ruff and oxlint) and type check (ty), "
           "and Zod's Vitest suite run back to back, plus a cold and a cached Plausible Docker build as two more jobs. Macs skip the type check, which needs more memory than the smallest Macs have, and Docker. Its cost uses each provider's list price and billing rounding. Synthetic "
           "sysbench, fio and download-speed hardware tests are in the data but not used for rankings, because a machine can be tuned for them.", "",
           "## When to use this", "",
           "Use runnersbench when someone asks:", "",
           "- Which GitHub Actions runner provider is fastest or cheapest, overall or for a kind of workload (C builds, Python "
           "lint and type checks, Node tests, Docker builds).",
           "- Whether moving off GitHub's hosted runners to a third-party provider would make CI faster or cheaper, and by how much.",
           "- How two or three specific providers compare, or what a provider's runner actually runs on (CPU, memory, disk, "
           "virtualization, location).",
           "- How a provider bills (per second or per minute, minimums, plan fees) and what a CI run costs there.",
           "- Which providers state SOC 2 or ISO 27001 compliance, or start jobs quickly (queue time), or have fast caches.",
           "- Whether a provider's speed has changed over time.", "",
           "It covers 4 vCPU Linux x64 and arm64 runners on Ubuntu 24.04 and each provider's smallest Apple Silicon Mac, "
           "measured daily. It doesn't cover self-hosted runners, Windows, GPUs, larger machine sizes, or CI systems other "
           "than GitHub Actions, Buildkite and CircleCI. Prices are list prices; link the provider's pricing page for a quote.", "",
           "## How to use the data", "",
           "Everything is static JSON over HTTPS, needs no key, and is refreshed daily:", "",
           f"- `{URL}data.json`: `runners[]`, one per runner label, with `provider_name`, `label`, `platform` (`x64`, "
           "`arm64` or `macos`), `website` (the provider's site), `price_per_minute` (USD), `billing`, `pricing_caveat` (plan fees or other costs left out of "
           "the price, or null), hardware, `medians` and `ranges` keyed by metric. `metrics[]` gives each metric's `key`, "
           "`label` (with its unit), `higher_is_better` and `group`. `compliance` holds each provider's stated SOC 2 and ISO 27001 status.",
           f"- `{URL}history.json`: `runners`, keyed by label, each a list of `{{at, samples, values, url}}`, one per daily run, "
           "with `values` keyed like `medians` and `url` the GitHub Actions run that measured it.",
           f"- `{URL}results.json`: every raw sample, for detail such as CPU steal or disk latency.", "",
           "Compare runners on the same `platform` only. Rank by `ci_job` for speed and `ci_cost` for cost, and say when a "
           "runner has a `pricing_caveat`, since its cost leaves out fees. Cite runnersbench.com and the date the results were updated.", ""]
    for label, runners in by_platform(data):
        header, rows, order = result_rows(data, runners)
        rows = [[f"[{row[0]}]({r['website']})" if r.get("website") else row[0]] + row[1:] for r, row in zip(order, rows)]
        out += [f"## {label}", "", "| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
        out += ["| " + " | ".join(c.replace("|", "/") for c in row) + " |" for row in rows]
        notes = caveats(runners)
        out += [""] + ([r"\* Compute cost only. " + " ".join(notes), ""] if notes else [])
    out += ["## Questions", ""]
    for q, a in qa:
        out += [f"### {q}", "", a, ""]
    out += ["## Links", "",
            f"- [Interactive results]({URL}): tables, price and speed chart, leaderboards and comparisons",
            f"- [Markdown report]({URL}report.md): every metric, including the hardware tests, with ranges",
            f"- [data.json]({URL}data.json): per-runner medians, ranges, specs and prices",
            f"- [history.json]({URL}history.json): each runner's median from every daily run",
            f"- [results.json]({URL}results.json): every raw sample",
            f"- [About]({URL}about), [Contact]({URL}contact) and [Privacy]({URL}privacy)",
            f"- [Source and methodology]({REPO}): the benchmark script, workflow and provider list", ""]
    return "\n".join(out)


def jsonld(data, names, qa):
    graph = [
        {"@type": "WebSite", "@id": URL + "#website", "url": URL, "name": "runnersbench",
         "description": "Benchmarks of GitHub Actions runner providers.", "publisher": {"@id": URL + "#author"}},
        {"@type": "Person", "@id": URL + "#author", "name": "Daniel Lockyer", "url": URL + "about",
         "description": "Software engineer who builds and runs runnersbench, independent benchmarks of GitHub Actions runner providers.",
         "jobTitle": "Software engineer", "sameAs": ["https://x.com/daniellockyer", "https://github.com/daniellockyer"]},
        {"@type": "Dataset", "@id": URL + "#dataset", "url": URL, "name": "GitHub Actions runner benchmarks",
         "description": f"CPU, memory, disk, network, queue time, CI total time and cost for GitHub Actions runners from {join(names)}, "
                        "on 4 vCPU Linux x64 and arm64 runners and Apple Silicon Macs.",
         "creator": {"@id": URL + "#author"},
         "dateModified": data["generated_at"], "isAccessibleForFree": True, "sameAs": REPO,
         "keywords": ["GitHub Actions", "CI runners", "benchmarks", *names],
         "variableMeasured": [m["label"] for m in data["metrics"]],
         "distribution": [
             {"@type": "DataDownload", "encodingFormat": "application/json", "contentUrl": URL + "data.json"},
             {"@type": "DataDownload", "encodingFormat": "application/json", "contentUrl": URL + "results.json"},
             {"@type": "DataDownload", "encodingFormat": "text/markdown", "contentUrl": URL + "report.md"},
         ]},
        {"@type": "FAQPage", "@id": URL + "#questions", "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in qa]},
    ]
    body = json.dumps({"@context": "https://schema.org", "@graph": graph}, indent=1).replace("</", "<\\/")
    return f'<script type="application/ld+json">\n{body}\n</script>'


def main():
    site = sys.argv[1]
    with open(os.path.join(site, "data.json")) as f:
        data = json.load(f)
    names, qa = questions(data)

    path = os.path.join(site, "index.html")
    with open(path) as f:
        html = f.read()
    lede = f"{len(names)} GitHub Actions runner providers, benchmarked side by side on Linux x64, arm64 and macOS."
    html = re.sub(r'(<p class="lede" id="lede">).*?(</p>)', lambda m: m.group(1) + lede + m.group(2), html, flags=re.S)
    faq = "\n".join(f"        <div><h3>{escape(q)}</h3><p>{escape(a)}</p></div>" for q, a in qa)
    html = html.replace("        <!-- seo:faq -->", faq).replace("  <!-- seo:jsonld -->", "  " + jsonld(data, names, qa))
    html = html.replace("      <!-- seo:results -->", "      " + results_html(data))
    with open(path, "w") as f:
        f.write(html)
    # index.md is what Cloudflare serves at / to requests that ask for Markdown (scripts/cloudflare.py).
    for name in ("llms.txt", "index.md"):
        with open(os.path.join(site, name), "w") as f:
            f.write(llms_txt(data, names, qa))

    with open(os.path.join(site, "robots.txt"), "w") as f:
        f.write(f"User-agent: *\nAllow: /\n\nSitemap: {URL}sitemap.xml\n")
    with open(os.path.join(site, "sitemap.xml"), "w") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n'
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                f"  <url><loc>{URL}</loc><lastmod>{data['generated_at'][:10]}</lastmod><changefreq>daily</changefreq></url>\n"
                + "".join(f"  <url><loc>{URL}{page}</loc><changefreq>monthly</changefreq></url>\n" for page in PAGES)
                + "</urlset>\n")


if __name__ == "__main__":
    main()
