"""Static checks for site/public (stdlib + pytest). Run: pytest site/tests

Guards: every internal link resolves, pages satisfy the strict CSP in _headers (no inline
script/style), SEO basics are present, and retired branding / private identifiers never ship.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

PUBLIC = Path(__file__).resolve().parents[1] / "public"
PAGES = sorted(PUBLIC.rglob("*.html"))

# Written with character classes so this file does not match its own scan.
FORBIDDEN = [r"open[l]edger", r"PENDING-PRIMARY-QUOTE", r"star[h]awk", r"\.ts\.n[e]t", r"\b100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+\b"]


class Scan(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.refs: list[str] = []
        self.inline_script = False
        self.style_attr = False
        self.style_tag = False
        self.title = False
        self.meta: dict[str, str] = {}
        self.canonical: str | None = None
        self.lang: str | None = None
        self._in_script_src = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "html":
            self.lang = a.get("lang")
        if "style" in a:
            self.style_attr = True
        if tag == "style":
            self.style_tag = True
        if tag == "script":
            if "src" in a:
                self.refs.append(a["src"])
                self._in_script_src = True
            else:
                self.inline_script = True
        if tag == "title":
            self.title = True
        if tag == "meta" and a.get("name"):
            self.meta[a["name"]] = a.get("content", "")
        if tag == "link":
            if a.get("rel") == "canonical":
                self.canonical = a.get("href")
            if a.get("href"):
                self.refs.append(a["href"])
        if tag == "a" and a.get("href"):
            self.refs.append(a["href"])


def scan(path: Path) -> Scan:
    s = Scan()
    s.feed(path.read_text(encoding="utf-8"))
    return s


def resolve(ref: str, page: Path) -> Path | None:
    """Map an internal href/src to a file under public/, or None if external/anchor."""
    if re.match(r"^(https?:|mailto:|#)", ref):
        return None
    ref = ref.split("#")[0].split("?")[0]
    target = PUBLIC / ref.lstrip("/") if ref.startswith("/") else page.parent / ref
    return target / "index.html" if (ref.endswith("/") or target.is_dir()) else target


def test_pages_exist():
    assert PUBLIC.joinpath("index.html").exists()
    assert PUBLIC.joinpath("docs", "index.html").exists()
    assert PUBLIC.joinpath("404.html").exists()


@pytest.mark.parametrize("page", PAGES, ids=lambda p: str(p.relative_to(PUBLIC)))
def test_internal_links_resolve(page: Path):
    for ref in scan(page).refs:
        target = resolve(ref, page)
        if target is not None:
            assert target.exists(), f"{page.name}: broken internal reference {ref!r}"


@pytest.mark.parametrize("page", PAGES, ids=lambda p: str(p.relative_to(PUBLIC)))
def test_csp_friendly(page: Path):
    s = scan(page)
    assert not s.inline_script, "inline <script> violates script-src 'self'"
    assert not s.style_attr, "style= attribute violates style-src 'self'"
    assert not s.style_tag, "<style> violates style-src 'self'"


@pytest.mark.parametrize("page", [p for p in PAGES if p.name != "404.html"], ids=lambda p: str(p.relative_to(PUBLIC)))
def test_seo_basics(page: Path):
    s = scan(page)
    assert s.lang == "en"
    assert s.title
    assert len(s.meta.get("description", "")) >= 50
    rel = page.relative_to(PUBLIC).as_posix()
    expected = "https://claritysources.com/" + ("" if rel == "index.html" else rel.removesuffix("index.html"))
    assert s.canonical == expected


def test_not_found_page_is_noindex():
    assert "noindex" in scan(PUBLIC / "404.html").meta.get("robots", "")


def test_disclaimer_on_every_page():
    for page in PAGES:
        assert "Not affiliated with any government agency" in page.read_text(encoding="utf-8"), page.name


def test_sitemap_lists_only_existing_pages():
    urls = re.findall(r"<loc>https://claritysources\.com(/[^<]*)</loc>", (PUBLIC / "sitemap.xml").read_text())
    assert urls, "sitemap has no URLs"
    for path in urls:
        assert (PUBLIC / path.lstrip("/") / "index.html" if path.endswith("/") else PUBLIC / path.lstrip("/")).exists(), path


def test_robots_points_at_sitemap():
    assert "Sitemap: https://claritysources.com/sitemap.xml" in (PUBLIC / "robots.txt").read_text()


def test_headers_file_has_strict_csp():
    text = (PUBLIC / "_headers").read_text()
    assert "default-src 'none'" in text
    assert "connect-src https://api.claritysources.com" in text
    assert "frame-ancestors 'none'" in text
    assert "unsafe-inline" not in text and "unsafe-eval" not in text


def test_no_forbidden_strings_in_public_files():
    for f in PUBLIC.rglob("*"):
        if f.is_file():
            body = f.read_text(encoding="utf-8", errors="replace")
            for pattern in FORBIDDEN:
                assert not re.search(pattern, body, re.IGNORECASE), f"{f.relative_to(PUBLIC)} matches forbidden /{pattern}/"



# ---------------------------------------------------------------- waitlist + legal pages (2026-12-23)
# Forms post cross-origin to the API Worker, which redirects back with ?r=<result>.

LEGAL_PAGES = ["waitlist/index.html", "privacy/index.html", "terms/index.html"]
SITE_LINKS = ["/docs/", "/waitlist/", "/privacy/", "/terms/"]
FORM_ACTIONS = {"https://api.claritysources.com/waitlist", "https://api.claritysources.com/waitlist/delete"}


def test_legal_pages_exist():
    for rel in LEGAL_PAGES:
        assert (PUBLIC / rel).is_file(), rel


def test_sitemap_lists_the_waitlist_and_legal_pages():
    sitemap = (PUBLIC / "sitemap.xml").read_text(encoding="utf-8")
    for rel in LEGAL_PAGES:
        assert f"<loc>https://claritysources.com/{rel.removesuffix('index.html')}</loc>" in sitemap, rel


@pytest.mark.parametrize("page", PAGES, ids=lambda p: str(p.relative_to(PUBLIC)))
def test_every_page_links_to_docs_waitlist_privacy_and_terms(page: Path):
    refs = scan(page).refs
    for target in SITE_LINKS:
        assert target in refs, f"{page.name}: no link to {target}"


def test_forms_post_only_to_the_api_waitlist_routes():
    actions = []
    for page in PAGES:
        actions += re.findall(r"<form\b[^>]*\baction=\"([^\"]+)\"", page.read_text(encoding="utf-8"))
    assert set(actions) == FORM_ACTIONS


def test_waitlist_form_has_email_field_and_honeypot():
    html = (PUBLIC / "waitlist" / "index.html").read_text(encoding="utf-8")
    form = re.search(r"<form\b.*?</form>", html, re.DOTALL).group(0)
    assert 'method="post"' in form
    assert 'name="email"' in form and 'type="email"' in form
    # Honeypot: a name no browser autofills, off-screen (CSS class hp), out of the tab order.
    block = re.search(r'<div class="hp" aria-hidden="true">.*?</div>', form, re.DOTALL)
    assert block, "honeypot block missing"
    field = re.search(r"<input\b[^>]*>", block.group(0)).group(0)
    assert 'name="cs_blank"' in field and 'type="text"' in field
    assert 'autocomplete="off"' in field and 'tabindex="-1"' in field
    assert 'name="website"' not in form and "Website" not in form, "autofill-prone honeypot name"
    assert 'name="source"' not in form, "the source label is a server-side constant"


def test_honeypot_is_kept_off_screen():
    css = (PUBLIC / "assets" / "style.css").read_text(encoding="utf-8")
    rule = re.search(r"\.hp\s*\{([^}]*)\}", css).group(1)
    assert "position: absolute" in rule and "-9999px" in rule and "overflow: hidden" in rule


def test_form_result_script_never_writes_html():
    script = (PUBLIC / "assets" / "form-result.js").read_text(encoding="utf-8")
    assert "innerHTML" not in script and "document.write" not in script
    assert "textContent" in script


def test_csp_form_action_allows_the_site_and_the_api_origin_only():
    text = (PUBLIC / "_headers").read_text(encoding="utf-8")
    csp = next(line for line in text.splitlines() if line.strip().startswith("Content-Security-Policy:"))
    directives = {}
    for directive in csp.split(":", 1)[1].split(";"):
        name, _, value = directive.strip().partition(" ")
        directives[name] = value.split()
    assert len(re.findall(r"form-action", text)) == 1
    # 'self' and the apex host cover the 303 back to the page (Chrome applies form-action to redirects).
    assert directives["form-action"] == ["'self'", "https://claritysources.com", "https://api.claritysources.com"]
    assert "form-action 'none'" not in text


def test_terms_page_carries_a_visible_draft_notice():
    html = (PUBLIC / "terms" / "index.html").read_text(encoding="utf-8")
    notice = re.search(r'<p class="draft">.*?</p>', html, re.DOTALL)
    assert notice, "draft notice missing"
    assert "not been reviewed by a lawyer" in notice.group(0)
    assert "do not yet name the operator" in notice.group(0)
    assert html.index('class="draft"') < html.index("<h2>"), "notice must sit above the first section"
    css = (PUBLIC / "assets" / "style.css").read_text(encoding="utf-8")
    assert re.search(r"\.draft\s*\{[^}]*border", css), "draft notice needs a visible border"


def test_both_forms_say_when_they_cannot_show_a_result():
    for rel in ("waitlist/index.html", "privacy/index.html"):
        html = (PUBLIC / rel).read_text(encoding="utf-8")
        assert "<noscript><p>Without JavaScript this page cannot show whether your request worked.</p></noscript>" in html, rel
