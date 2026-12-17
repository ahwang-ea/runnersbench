#!/usr/bin/env python3
"""Set up the Cloudflare rules that let agents ask runnersbench.com for Markdown, then check them.

GitHub Pages can't vary a response by request header, so Cloudflare, proxying the domain, does it with rules
rather than a Worker, which keeps every request free and unlimited:

- a URL rewrite serves /index.md (a copy of llms.txt that scripts/seo.py writes) at / to requests whose Accept
  header asks for text/markdown; GitHub Pages already serves .md files as text/markdown;
- a custom error rule answers those requests' 404s with a short Markdown body;
- response header rules add Vary: Accept, so caches never hand the Markdown to a browser, and label the 404 body
  as Markdown, since custom error rules only offer a few content types.

Rules are found by their ref, so running this again updates them and leaves any other rules in the zone alone.
The domain's DNS records must be proxied (orange cloud) for the rules to apply.

Usage: CLOUDFLARE_API_TOKEN=... scripts/cloudflare.py [--check-only]
The token needs Zone > Transform Rules: Edit and Zone > Custom Error Rules: Edit on runnersbench.com.
"""

import json
import os
import sys
import urllib.error
import urllib.request

ZONE = "runnersbench.com"
SITE = f"https://{ZONE}"
REF = "runnersbench-"
WANTS_MARKDOWN = 'any(http.request.headers["accept"][*] contains "text/markdown")'
NOT_FOUND = ("# Not found\n\nThere's no page at this address on runnersbench.com.\n\n"
             f"- [llms.txt]({SITE}/llms.txt): the latest benchmark results and how to use them\n"
             f"- [data.json]({SITE}/data.json): per-runner medians, specs and prices\n"
             f"- [Sitemap]({SITE}/sitemap.xml)\n")

RULES = {
    "http_request_transform": [{
        "ref": REF + "markdown-home",
        "description": "Serve index.md at / to agents that ask for Markdown",
        "expression": f'http.request.uri.path in {{"/" "/index.html"}} and {WANTS_MARKDOWN}',
        "action": "rewrite",
        "action_parameters": {"uri": {"path": {"value": "/index.md"}}},
    }],
    "http_custom_errors": [{
        "ref": REF + "markdown-404",
        "description": "Answer agents' 404s in Markdown",
        "expression": f"http.response.code eq 404 and {WANTS_MARKDOWN}",
        "action": "serve_error",
        "action_parameters": {"content": NOT_FOUND, "content_type": "text/plain", "status_code": 404},
    }],
    "http_response_headers_transform": [{
        "ref": REF + "vary-accept",
        "description": "Responses vary by Accept, since / can be HTML or Markdown",
        "expression": "true",
        "action": "rewrite",
        "action_parameters": {"headers": {"Vary": {"operation": "set", "value": "Accept, Accept-Encoding"}}},
    }, {
        "ref": REF + "markdown-404-type",
        "description": "Label agents' 404 body as Markdown",
        "expression": f"http.response.code eq 404 and {WANTS_MARKDOWN}",
        "action": "rewrite",
        "action_parameters": {"headers": {"Content-Type": {"operation": "set", "value": "text/markdown; charset=utf-8"}}},
    }],
}


def api(method, path, body=None):
    req = urllib.request.Request(f"https://api.cloudflare.com/client/v4{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {os.environ['CLOUDFLARE_API_TOKEN']}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.load(resp)["result"]
    except urllib.error.HTTPError as e:
        if e.code == 404 and method == "GET":
            return None
        raise SystemExit(f"{method} {path}: {e.code} {e.read().decode()}")


def apply():
    zone = api("GET", f"/zones?name={ZONE}")[0]["id"]
    for phase, rules in RULES.items():
        current = api("GET", f"/zones/{zone}/rulesets/phases/{phase}/entrypoint")
        # Rules this script didn't create stay, ahead of ours; the API rejects the read-only fields it returns.
        keep = [{k: v for k, v in r.items() if k not in ("id", "version", "last_updated")}
                for r in (current or {}).get("rules", []) if not r.get("ref", "").startswith(REF)]
        api("PUT", f"/zones/{zone}/rulesets/phases/{phase}/entrypoint", {"rules": keep + rules})
        print(f"{phase}: {len(rules)} rule(s) set, {len(keep)} other(s) kept")


def fetch(path, accept):
    req = urllib.request.Request(SITE + path, headers={"Accept": accept, "User-Agent": "runnersbench-check"})
    try:
        resp = urllib.request.urlopen(req, timeout=30)
    except urllib.error.HTTPError as e:
        resp = e
    return resp.status, resp.headers, resp.read().decode(errors="replace")


def check():
    """The is-agentic.com checks: Markdown at / with Vary: Accept, HTML for browsers, and Markdown 404s."""
    results = []
    status, headers, body = fetch("/", "text/markdown")
    results += [("/ as Markdown is 200", status == 200),
                ("/ as Markdown has Content-Type text/markdown", headers.get("Content-Type", "").startswith("text/markdown")),
                ("/ as Markdown has Vary: Accept", "accept" in [v.strip().lower() for v in headers.get("Vary", "").split(",")]),
                ("/ as Markdown has a Markdown body", body.startswith("# runnersbench"))]
    status, headers, body = fetch("/", "text/html")
    results += [("/ as HTML is still HTML", status == 200 and headers.get("Content-Type", "").startswith("text/html") and "<html" in body)]
    status, headers, body = fetch("/no-such-page-check", "text/markdown")
    results += [("missing page as Markdown is 404", status == 404),
                ("missing page as Markdown has Content-Type text/markdown", headers.get("Content-Type", "").startswith("text/markdown")),
                ("missing page as Markdown links llms.txt", "llms.txt" in body and len(body) >= 20)]
    status, headers, _ = fetch("/no-such-page-check", "text/html")
    results += [("missing page as HTML is still an HTML 404", status == 404 and headers.get("Content-Type", "").startswith("text/html"))]
    for name, ok in results:
        print(f"{'pass' if ok else 'FAIL'}  {name}")
    return all(ok for _, ok in results)


if __name__ == "__main__":
    if "--check-only" not in sys.argv:
        apply()
    sys.exit(0 if check() else 1)
