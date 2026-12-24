#!/usr/bin/env python3
"""Idempotent Cloudflare deploy for claritysources.com: zone settings, DNS, Pages, Worker, verification.

Usage:  cf_deploy.py {status|settings|dns|d1|pages|worker|billing|verify|all} [--workers-subdomain NAME]

Env:    CLOUDFLARE_API_TOKEN  required for everything except `verify` (never printed, never logged)
        CLOUDFLARE_ACCOUNT_ID optional, otherwise read from the zone

Design:
  * Re-runnable. Every step reads current state first and only changes what differs.
  * Never deletes DNS records; a conflicting duplicate is reported and skipped.
  * Phase-aware Worker deploy: while the zone is not `active`, deploy to workers.dev only
    (custom domains need an active zone); once active, deploy with worker/wrangler.toml.
  * Stdlib only, plus a pinned `npx wrangler@<WRANGLER_VERSION>` for the two upload steps. Runs
    unchanged on a laptop, the operator node or a CI runner. It contains no host or secret material.
  * `all` runs billing (free-tier guard), settings, d1, worker, pages, dns, then verify, and halts at the
    first failed step. The Worker goes out before Pages so the waitlist form is never live ahead of the
    route that serves it. Only reads are retried after a 5xx or network error, never POST/PUT/PATCH.
  * `d1` creates the waitlist database (free tier, behind the billing guard), applies worker/waitlist.sql
    idempotently and prints the binding block to commit. The Worker deploy refuses when the waitlist flag
    and the binding disagree with the account.
  * wrangler gets an allowlisted environment, not the caller's. All output is redacted, including
    uncaught exceptions.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import time
import tomllib
import traceback
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn

REPO = Path(__file__).resolve().parent.parent
ZONE = "claritysources.com"
PAGES_PROJECT = "claritysources"
API_HOST = "api." + ZONE
SITE_HOSTS = [ZONE, "www." + ZONE]
WORKER_NAME = "weather-api-worker"
WORKER_DIR = REPO / "worker"
SITE_DIR = REPO / "site" / "public"
# Waitlist storage (worker/waitlist.ts): one D1 database, bound by the id committed in wrangler.toml.
D1_NAME = "claritysources-waitlist"
D1_BINDING = "WAITLIST_DB"
WAITLIST_FLAG = "WAITLIST_ENABLED"
WAITLIST_SCHEMA = WORKER_DIR / "waitlist.sql"
# Exact pin (F3): npx runs this package with the Cloudflare token in its environment, so it must not float.
# 4.177.0 was both cached and the latest 4.x on the operator node on 2026-12-22. Bump it deliberately.
WRANGLER_VERSION = "4.177.0"
WRANGLER = ["npx", "--yes", f"wrangler@{WRANGLER_VERSION}"]
# Kept below the 900 s turn cap of the build driver so a hang surfaces as a failed step (F4).
WRANGLER_TIMEOUT_S = 600
# The only variables wrangler inherits (F2); the token and account id are added explicitly.
WRANGLER_ENV_PASSTHROUGH = (
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "TERM",
    "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
    "NPM_CONFIG_PREFIX", "NPM_CONFIG_CACHE", "npm_config_prefix", "npm_config_cache",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
)
# Only reads may be retried after a 5xx or a network error: a write may already have landed (F1).
RETRY_SAFE_METHODS = {"GET", "HEAD"}
TOKEN = os.environ.get("CLOUDFLARE_API_TOKEN", "")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# Secret-shaped text that must never print even when it is not the exact TOKEN (F6).
SECRET_PATTERNS = [
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1***"),
    (re.compile(r"(?i)(CLOUDFLARE_API_TOKEN\s*[=:]\s*)\S+"), r"\1***"),
    (re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{40}(?![A-Za-z0-9_-])"), "***"),
]

DESIRED_SETTINGS = {
    "ssl": "strict",
    "always_use_https": "on",
    "min_tls_version": "1.2",
    "automatic_https_rewrites": "on",
    "tls_1_3": "on",
}
# This domain sends no mail today: publish a null SPF and a reject-all DMARC (plan 12.5 #13).
# Revisit both when Email Routing or outbound mail is enabled.
BASELINE_TXT = [
    (ZONE, "v=spf1 -all"),
    ("_dmarc." + ZONE, "v=DMARC1; p=reject; sp=reject; adkim=s; aspf=s"),
]


def redact(text: str) -> str:
    if TOKEN:
        text = text.replace(TOKEN, "***")
    for pattern, repl in SECRET_PATTERNS:
        text = pattern.sub(repl, text)
    return text


def redacted_excepthook(exc_type: type, exc: BaseException, tb: object) -> None:
    """Uncaught errors print a redacted traceback (no locals) instead of Python's raw one (F6)."""
    print(redact("".join(traceback.format_exception(exc_type, exc, tb))), file=sys.stderr, flush=True)


def say(*parts: object) -> None:
    print(redact(" ".join(str(p) for p in parts)), flush=True)


def fail(message: str) -> NoReturn:
    say("FAIL:", message)
    sys.exit(1)


def errmsg(payload: object) -> str:
    if isinstance(payload, dict):
        msgs = [str(e.get("message", ""))[:160] for e in (payload.get("errors") or []) if isinstance(e, dict)]
        return "; ".join(m for m in msgs if m) or "unknown error"
    return "unknown error"


def api(method: str, path: str, body: object = None, retries: int = 3) -> tuple[int, dict]:
    url = "https://api.cloudflare.com/client/v4" + path
    data = json.dumps(body).encode() if body is not None else None
    for attempt in range(retries):
        req = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json", "User-Agent": "claritysources-deploy/0.1"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = {"errors": [{"message": raw[:160].decode("utf-8", "replace")}]}
            # A 429 was refused before processing, so any method may retry it; a 5xx may have been applied.
            retryable = exc.code == 429 or (method in RETRY_SAFE_METHODS and exc.code in (500, 502, 503, 504))
            if retryable and attempt < retries - 1:
                time.sleep(2 ** (attempt + 1))
                continue
            return exc.code, payload if isinstance(payload, dict) else {}
        except (urllib.error.URLError, TimeoutError) as exc:
            if method in RETRY_SAFE_METHODS and attempt < retries - 1:
                time.sleep(2)
                continue
            return 0, {"errors": [{"message": type(exc).__name__}]}
    return 0, {}


class Ctx:
    """Zone and account facts, read once per run."""

    def __init__(self) -> None:
        if not TOKEN:
            fail("CLOUDFLARE_API_TOKEN is not set")
        st, j = api("GET", "/zones?name=" + ZONE)
        if st != 200 or not j.get("result"):
            fail("zone lookup failed: " + errmsg(j))
        z = j["result"][0]
        self.zone_id: str = z["id"]
        self.zone_status: str = z["status"]
        self.name_servers: list[str] = z.get("name_servers") or []
        self.zone_plan: str = (z.get("plan") or {}).get("name") or "?"
        self.account_id: str = os.environ.get("CLOUDFLARE_ACCOUNT_ID") or z["account"]["id"]

    @property
    def active(self) -> bool:
        return self.zone_status == "active"


def run_wrangler(ctx: Ctx, args: list[str], cwd: Path) -> tuple[int, str]:
    env = {k: os.environ[k] for k in WRANGLER_ENV_PASSTHROUGH if k in os.environ}
    env.update(
        CLOUDFLARE_API_TOKEN=TOKEN,
        CLOUDFLARE_ACCOUNT_ID=ctx.account_id,
        CI="1",
        NO_COLOR="1",
        FORCE_COLOR="0",
        WRANGLER_SEND_METRICS="false",
    )
    try:
        proc = subprocess.run(
            WRANGLER + args, cwd=cwd, env=env, capture_output=True, text=True, timeout=WRANGLER_TIMEOUT_S, check=False
        )
        code, raw = proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired as exc:
        partial = [p.decode("utf-8", "replace") if isinstance(p, bytes) else (p or "") for p in (exc.stdout, exc.stderr)]
        code, raw = 124, "".join(partial) + f" [wrangler timed out after {WRANGLER_TIMEOUT_S}s]"
    out = redact(ANSI.sub("", raw))
    lines = [ln.rstrip() for ln in out.splitlines() if ln.strip() and "update available" not in ln.lower()]
    say("\n".join("  | " + ln for ln in lines[-22:]))
    say("  wrangler exit", code)
    return code, out


# ---------------------------------------------------------------- settings / dns


def cmd_settings(ctx: Ctx) -> bool:
    ok = True
    for key, want in DESIRED_SETTINGS.items():
        st, j = api("GET", f"/zones/{ctx.zone_id}/settings/{key}")
        have = (j.get("result") or {}).get("value") if st == 200 else None
        if have == want:
            say(f"setting {key}: ok ({want})")
            continue
        st, j = api("PATCH", f"/zones/{ctx.zone_id}/settings/{key}", {"value": want})
        good = st == 200
        ok &= good
        say(f"setting {key}: {have} -> {want}: " + ("changed" if good else "FAILED " + errmsg(j)))
    return ok


def norm(content: str) -> str:
    return content.strip().strip('"')


def upsert_dns(ctx: Ctx, rtype: str, name: str, content: str, proxied: bool | None = None) -> bool:
    st, j = api("GET", f"/zones/{ctx.zone_id}/dns_records?type={rtype}&name={name}")
    if st != 200:
        say(f"dns {rtype} {name}: lookup FAILED {errmsg(j)}")
        return False
    recs = j.get("result") or []
    body: dict = {"type": rtype, "name": name, "content": content, "ttl": 1}
    if proxied is not None:
        body["proxied"] = proxied
    if not recs:
        st, j = api("POST", f"/zones/{ctx.zone_id}/dns_records", body)
        say(f"dns {rtype} {name}: " + ("created" if st == 200 else "create FAILED " + errmsg(j)))
        return st == 200
    if len(recs) > 1:
        say(f"dns {rtype} {name}: SKIPPED, {len(recs)} existing records (resolve manually)")
        return False
    cur = recs[0]
    same = norm(cur.get("content", "")).lower() == norm(content).lower() and (proxied is None or cur.get("proxied") == proxied)
    if same:
        say(f"dns {rtype} {name}: ok")
        return True
    st, j = api("PATCH", f"/zones/{ctx.zone_id}/dns_records/{cur['id']}", body)
    say(f"dns {rtype} {name}: " + ("updated" if st == 200 else "update FAILED " + errmsg(j)))
    return st == 200


def pages_subdomain(ctx: Ctx) -> str | None:
    st, j = api("GET", f"/accounts/{ctx.account_id}/pages/projects/{PAGES_PROJECT}")
    return (j.get("result") or {}).get("subdomain") if st == 200 else None


def cmd_dns(ctx: Ctx) -> bool:
    ok = True
    for name, content in BASELINE_TXT:
        ok &= upsert_dns(ctx, "TXT", name, content)
    sub = pages_subdomain(ctx)
    if sub:
        for host in SITE_HOSTS:
            ok &= upsert_dns(ctx, "CNAME", host, sub, proxied=True)
    else:
        say("dns site CNAMEs: skipped (Pages project does not exist yet; run `pages` first)")
    # api.<zone> is created and owned by the Worker Custom Domain; never hand-edit it.
    return ok


# ---------------------------------------------------------------- pages


def cmd_pages(ctx: Ctx) -> bool:
    base = f"/accounts/{ctx.account_id}/pages/projects"
    st, j = api("GET", f"{base}/{PAGES_PROJECT}")
    if st == 404 or (st != 200 and "not found" in errmsg(j).lower()):
        st, j = api("POST", base, {"name": PAGES_PROJECT, "production_branch": "main"})
        if st != 200:
            say("pages project create FAILED:", errmsg(j))
            return False
        say("pages project: created", PAGES_PROJECT)
    elif st != 200:
        say("pages project lookup FAILED:", errmsg(j))
        return False
    else:
        say("pages project: exists", PAGES_PROJECT)

    if not (SITE_DIR / "index.html").exists():
        say("pages deploy: FAILED, site/public/index.html missing")
        return False
    code, _ = run_wrangler(
        ctx,
        ["pages", "deploy", str(SITE_DIR), "--project-name", PAGES_PROJECT, "--branch", "main", "--commit-dirty=true"],
        REPO,
    )
    if code != 0:
        return False

    st, j = api("GET", f"{base}/{PAGES_PROJECT}/domains")
    have = {d.get("name"): d.get("status") for d in (j.get("result") or [])} if st == 200 else {}
    ok = True
    for host in SITE_HOSTS:
        if host in have:
            say(f"pages domain {host}: present ({have[host]})")
            continue
        st, j = api("POST", f"{base}/{PAGES_PROJECT}/domains", {"name": host})
        good = st == 200
        ok &= good
        say(f"pages domain {host}: " + (f"attached ({(j.get('result') or {}).get('status')})" if good else "attach FAILED " + errmsg(j)))
    return ok


# ---------------------------------------------------------------- d1


def d1_lookup(ctx: Ctx) -> dict | None:
    """The waitlist database read by name, or None when it does not exist yet. A read error stops the run."""
    st, j = api("GET", f"/accounts/{ctx.account_id}/d1/database?name={D1_NAME}&per_page=100")
    if st != 200:
        fail("d1 lookup failed: " + errmsg(j))
    return next((db for db in j.get("result") or [] if db.get("name") == D1_NAME), None)


def d1_query(ctx: Ctx, database_id: str, sql: str) -> list[list[dict]]:
    """Runs statements through the D1 REST API and returns the rows of each. A POST: never retried."""
    st, j = api("POST", f"/accounts/{ctx.account_id}/d1/database/{database_id}/query", {"sql": sql})
    if st != 200 or not j.get("success"):
        fail("d1 query failed: " + errmsg(j))
    return [list(part.get("results") or []) for part in j.get("result") or []]


def waitlist_config(committed: Path) -> tuple[bool, bool]:
    """(flag on, database bound) as declared in the committed Worker config."""
    cfg = tomllib.loads(committed.read_text())
    flag = str((cfg.get("vars") or {}).get(WAITLIST_FLAG, "false")).lower() == "true"
    bound = [d for d in cfg.get("d1_databases") or [] if d.get("database_name") == D1_NAME]
    return flag, bool(bound)


def check_d1_binding(committed: Path, database_id: str) -> bool:
    """The Worker binds the database by id. Print the block to commit, or fail on a mismatch."""
    cfg = tomllib.loads(committed.read_text())
    mine = [d for d in cfg.get("d1_databases") or [] if d.get("database_name") == D1_NAME]
    if not mine:
        say(
            "d1 binding: not in worker/wrangler.toml yet. Add and commit, then set " + WAITLIST_FLAG + ' = "true" to open:',
            "\n".join((
                "[[d1_databases]]",
                f'binding = "{D1_BINDING}"',
                f'database_name = "{D1_NAME}"',
                f'database_id = "{database_id}"',
            ))
        )
        return True
    ok = mine[0].get("binding") == D1_BINDING and mine[0].get("database_id") == database_id
    say("d1 binding: ok" if ok else "d1 binding: FAILED, wrangler.toml does not point at the live database, expected " + database_id)
    return ok


def cmd_d1(ctx: Ctx, guard: bool = True) -> bool:
    """Create the waitlist database if missing, apply worker/waitlist.sql, check the committed binding."""
    if guard and not cmd_billing(ctx):
        say("d1: refused, the billing guard did not prove a free account")
        return False
    if not WAITLIST_SCHEMA.exists():
        say(f"d1: FAILED, {WAITLIST_SCHEMA.name} is missing")
        return False
    db = d1_lookup(ctx)
    if db is None:
        st, j = api("POST", f"/accounts/{ctx.account_id}/d1/database", {"name": D1_NAME})
        if st != 200 or not (j.get("result") or {}).get("uuid"):
            say("d1 database: create FAILED", errmsg(j))
            return False
        db = j["result"]
        say(f"d1 database: created {D1_NAME}")
    else:
        say(f"d1 database: exists {D1_NAME}")
    database_id = db["uuid"]

    sql = WAITLIST_SCHEMA.read_text()
    d1_query(ctx, database_id, sql)
    have = {row.get("name") for row in d1_query(ctx, database_id, "SELECT name FROM sqlite_master WHERE tbl_name = 'waitlist'")[0]}
    want = set(re.findall(r"CREATE (?:TABLE|INDEX) IF NOT EXISTS (\w+)", sql))
    if not want <= have:
        say("d1 schema: FAILED, missing", sorted(want - have))
        return False
    say("d1 schema: ok", sorted(have))
    return check_d1_binding(WORKER_DIR / "wrangler.toml", database_id)


def check_waitlist_consistent(ctx: Ctx, committed: Path) -> bool:
    """Refuse a Worker deploy whose waitlist flag or binding disagrees with the account."""
    flag, bound = waitlist_config(committed)
    if not flag and not bound:
        return True  # the feature is fully off: nothing to agree on
    db = d1_lookup(ctx)
    if db is None:
        why = "enables the flag" if flag else "binds the database"
        say(f"worker: WAITLIST refused - wrangler.toml {why} but {D1_NAME} does not exist; run `d1` first")
        return False
    if not check_d1_binding(committed, db["uuid"]):
        return False
    if not bound:
        say("worker: WAITLIST refused - the flag is on but wrangler.toml has no binding; run `d1` for the block to commit")
        return False
    say(f"worker: waitlist {'ON' if flag else 'off'} (database bound)")
    return True


# ---------------------------------------------------------------- worker


def ensure_workers_subdomain(ctx: Ctx, wanted: str) -> str | None:
    st, j = api("GET", f"/accounts/{ctx.account_id}/workers/subdomain")
    sub = (j.get("result") or {}).get("subdomain") if st == 200 else None
    if sub:
        say("workers.dev subdomain: exists", sub)
        return sub
    st, j = api("PUT", f"/accounts/{ctx.account_id}/workers/subdomain", {"subdomain": wanted})
    if st == 200:
        say("workers.dev subdomain: registered", wanted)
        return wanted
    say("workers.dev subdomain register FAILED:", errmsg(j))
    return None


def cmd_worker(ctx: Ctx, workers_subdomain: str) -> bool:
    committed = WORKER_DIR / "wrangler.toml"
    if ctx.active:
        if not check_waitlist_consistent(ctx, committed):
            return False
        say("worker: zone active, deploying committed config (custom domain", API_HOST + ")")
        code, _ = run_wrangler(ctx, ["deploy", "--config", str(committed)], WORKER_DIR)
        return code == 0
    say(f"worker: zone is '{ctx.zone_status}', phase 1 deploy to workers.dev only (custom domain waits for activation)")
    sub = ensure_workers_subdomain(ctx, workers_subdomain)
    if not sub:
        return False
    cfg = tomllib.loads(committed.read_text())
    phase1 = WORKER_DIR / "wrangler.phase1.toml"
    phase1.write_text(
        f'name = "{cfg["name"]}"\nmain = "{cfg["main"]}"\ncompatibility_date = "{cfg["compatibility_date"]}"\n'
        "workers_dev = true\npreview_urls = false\n\n[observability]\nenabled = true\n\n[observability.logs]\ninvocation_logs = false\n"
    )
    try:
        code, _ = run_wrangler(ctx, ["deploy", "--config", str(phase1)], WORKER_DIR)
    finally:
        phase1.unlink(missing_ok=True)
    return code == 0


# ---------------------------------------------------------------- status / verify


def cmd_status(ctx: Ctx) -> bool:
    say(f"zone {ZONE}: status={ctx.zone_status} plan={ctx.zone_plan} ns={','.join(ctx.name_servers)}")
    st, j = api("GET", f"/zones/{ctx.zone_id}/dns_records?per_page=100")
    for r in (j.get("result") or []) if st == 200 else []:
        say(f"  dns {r['type']:5} {r['name']} -> {str(r.get('content'))[:60]} proxied={r.get('proxied')}")
    st, j = api("GET", f"/accounts/{ctx.account_id}/pages/projects/{PAGES_PROJECT}")
    if st == 200:
        res = j["result"]
        latest = res.get("latest_deployment") or {}
        say(f"pages {PAGES_PROJECT}: subdomain={res.get('subdomain')} domains={res.get('domains')} latest={latest.get('url')} stage={(latest.get('latest_stage') or {}).get('status')}")
    else:
        say(f"pages {PAGES_PROJECT}: absent ({errmsg(j)})")
    st, j = api("GET", f"/accounts/{ctx.account_id}/workers/scripts")
    say("workers scripts:", [s.get("id") for s in (j.get("result") or [])] if st == 200 else errmsg(j))
    st, j = api("GET", f"/accounts/{ctx.account_id}/workers/domains")
    say("worker custom domains:", [d.get("hostname") for d in (j.get("result") or [])] if st == 200 else errmsg(j))
    st, j = api("GET", f"/accounts/{ctx.account_id}/workers/subdomain")
    say("workers.dev subdomain:", (j.get("result") or {}).get("subdomain") if st == 200 else "none")
    st, j = api("GET", f"/accounts/{ctx.account_id}/d1/database?per_page=100")
    say("d1 databases:", [f"{d.get('name')} ({d.get('uuid')})" for d in (j.get("result") or [])] if st == 200 else errmsg(j))
    return True


def cmd_billing(ctx: Ctx) -> bool:
    """Free-tier guard: list subscriptions and fail if any active one has a price above zero."""
    answered, paid = False, []
    for path in (f"/accounts/{ctx.account_id}/subscriptions", "/user/subscriptions"):
        st, j = api("GET", path)
        label = path.split("/")[1]
        if st != 200:
            say(f"billing {label}: unavailable (http {st}: {errmsg(j)})")
            continue
        answered = True
        subs = j.get("result") or []
        say(f"billing {label}: {len(subs)} subscription(s)")
        for s in subs:
            name = (s.get("rate_plan") or {}).get("public_name") or (s.get("product") or {}).get("name") or "?"
            price, state = s.get("price") or 0, s.get("state")
            say(f"  sub: {name} price={price} {s.get('currency')} state={state}")
            if float(price) > 0 and state not in ("Cancelled", "Expired", "Failed"):
                paid.append(name)
    say(f"zone plan: {ctx.zone_plan}")
    if paid:
        say("billing: PAID SUBSCRIPTION(S) PRESENT:", ", ".join(paid))
    elif answered:
        say("billing: no paid subscription (all listed prices are 0)")
    else:
        say("billing: could not be read via API; zone plan above is the only evidence")
    return not paid and answered


def tls_info(host: str) -> dict:
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((host, 443), timeout=10) as sock, ctx.wrap_socket(sock, server_hostname=host) as tls:
            cert = tls.getpeercert()
        not_after = datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)
        issuer = dict(x[0] for x in cert["issuer"]).get("organizationName")
        return {"valid": True, "days_left": (not_after - datetime.now(UTC)).days, "issuer": issuer}
    except Exception as exc:  # noqa: BLE001 - report any TLS/DNS failure as a failed check
        return {"valid": False, "error": type(exc).__name__ + ": " + str(exc)[:100]}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url: str, follow: bool = True) -> tuple[int, dict, str]:
    opener = urllib.request.build_opener() if follow else urllib.request.build_opener(NoRedirect)
    req = urllib.request.Request(url, headers={"User-Agent": "claritysources-deploy-verify/0.1", "Accept": "*/*"})
    try:
        with opener.open(req, timeout=20) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read(200_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read(200_000).decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return 0, {}, type(exc).__name__ + ": " + str(exc)[:100]


def waitlist_expected() -> bool:
    """Whether the committed Worker config opens the waitlist. `verify` reads the file: it has no token."""
    return waitlist_config(WORKER_DIR / "wrangler.toml")[0]


def post(url: str, form: dict[str, str], headers: dict[str, str]) -> tuple[int, str]:
    """POSTs a urlencoded body. Used for the negative-path check only, which must be refused."""
    req = urllib.request.Request(
        url,
        data=urllib.parse.urlencode(form).encode(),
        method="POST",
        headers={"User-Agent": "claritysources-deploy-verify/0.1", "Content-Type": "application/x-www-form-urlencoded", **headers},
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=20) as resp:
            return resp.status, resp.read(100_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(100_000).decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001 - report any failure as a failed check
        return 0, type(exc).__name__ + ": " + str(exc)[:100]


def cmd_verify(extra_hosts: list[str] | None = None) -> bool:
    checks: list[tuple[str, tuple[int, ...], str | None, bool]] = [
        (f"https://{API_HOST}/health", (200,), '"ok":true', True),
        (f"https://{API_HOST}/v1/status", (200,), '"published":false', True),
        (f"https://{API_HOST}/v1/stations/USW00094728", (503,), "dataset_not_published", True),
        (f"https://{ZONE}/", (200,), "Clarity Sources", True),
        (f"https://{ZONE}/docs/", (200,), "API documentation", True),
        (f"https://{ZONE}/robots.txt", (200,), "Sitemap:", True),
        (f"https://www.{ZONE}/", (200, 301, 308), None, True),
        (f"http://{ZONE}/", (301, 308), None, False),
    ]
    if waitlist_expected():
        checks += [
            # GET answers 405 since the public count route was removed: 405 proves the route is live with the
            # flag on (flag off answers 404) without exposing any count.
            (f"https://{API_HOST}/waitlist", (405,), "method_not_allowed", True),
            (f"https://{ZONE}/waitlist/", (200,), "Join the waitlist", True),
            (f"https://{ZONE}/privacy/", (200,), "Privacy policy", True),
            (f"https://{ZONE}/terms/", (200,), "Terms of use", True),
        ]
    else:
        # Flag off: the routes must be absent, and the form page must not be live ahead of the route serving it.
        checks += [
            (f"https://{API_HOST}/waitlist", (404,), "not_found", True),
            (f"https://{ZONE}/waitlist/", (404,), None, True),
        ]
    for url in extra_hosts or []:
        checks.append((url, (200,), None, True))
    results = []
    ok = True
    for url, codes, needle, follow in checks:
        status, headers, body = fetch(url, follow)
        good = status in codes and (needle is None or needle in body)
        ok &= good
        results.append({"url": url, "status": status, "expect": list(codes), "ok": good, "server": headers.get("server")})
    if waitlist_expected():
        # Negative path: a POST without an Origin header is refused before anything can be stored.
        status, body = post(f"https://{API_HOST}/waitlist", {"email": "nobody@example.com"}, {"Accept": "application/json"})
        good = status == 403 and "forbidden_origin" in body
        ok &= good
        results.append({"url": API_HOST + "/waitlist (POST without Origin)", "status": status, "expect": [403], "ok": good})
        # Positive path without side effects: a sign-up with the honeypot filled is answered like a success
        # (303 back to the page for a form post, 201 for JSON) and stores nothing.
        status, body = post(f"https://{API_HOST}/waitlist", {"email": "nobody@example.com", "cs_blank": "x"}, {"Origin": f"https://{ZONE}"})
        good = status in (303, 201) and (status == 303 or '"added"' in body)
        ok &= good
        results.append({"url": API_HOST + "/waitlist (POST with honeypot filled)", "status": status, "expect": [303, 201], "ok": good})
    for host in (API_HOST, ZONE):
        info = tls_info(host)
        ok &= bool(info.get("valid")) and info.get("days_left", 0) > 14
        results.append({"tls": host, **info})
    for host in (API_HOST, ZONE, "www." + ZONE):
        try:
            ips = sorted({ai[4][0] for ai in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)})
        except OSError as exc:
            ips = [type(exc).__name__]
            ok = False
        results.append({"dns": host, "addrs": ips[:4]})
    say(json.dumps({"ok": ok, "checked_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "results": results}, indent=1))
    return ok


def main() -> int:
    sys.excepthook = redacted_excepthook
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["status", "settings", "dns", "d1", "pages", "worker", "billing", "verify", "all"])
    parser.add_argument("--workers-subdomain", default="claritysources", help="account workers.dev name to register if none exists")
    parser.add_argument("--extra-url", action="append", default=[], help="additional URL that must return 200 (verify)")
    args = parser.parse_args()

    if args.command == "verify":
        return 0 if cmd_verify(args.extra_url) else 1

    ctx = Ctx()
    say(f"zone {ZONE} status={ctx.zone_status} (account {ctx.account_id[:6]}...)")
    steps = {
        "status": lambda: cmd_status(ctx),
        "settings": lambda: cmd_settings(ctx),
        "dns": lambda: cmd_dns(ctx),
        "d1": lambda: cmd_d1(ctx, guard=args.command != "all"),
        "pages": lambda: cmd_pages(ctx),
        "worker": lambda: cmd_worker(ctx, args.workers_subdomain),
        "billing": lambda: cmd_billing(ctx),
    }
    order = ["billing", "settings", "d1", "worker", "pages", "dns"] if args.command == "all" else [args.command]
    ok = True
    for name in order:
        say(f"== {name}")
        if not steps[name]():
            say(f"FAIL: step '{name}' failed" + ("; remaining steps skipped" if len(order) > 1 else ""))
            return 1
    if args.command == "all":
        say("== verify")
        ok &= cmd_verify(args.extra_url)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
