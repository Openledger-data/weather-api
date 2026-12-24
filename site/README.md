# site

Static site for claritysources.com, served by Cloudflare Pages from `site/public/`.

- `public/index.html`: landing page with a live API status badge (`assets/status.js`, one GET to `/health`).
- `public/docs/index.html`: API documentation preview. The JSON examples are asserted against the
  Worker's real responses by `worker/test/core.test.ts`, so docs cannot drift from the code.
- `public/_headers`: strict CSP (no inline script/style), `nosniff`, frame denial, `noindex` on the
  `*.pages.dev` aliases.
- `public/404.html`, `robots.txt`, `sitemap.xml`, `favicon.svg`, `assets/`.
- `tests/test_site.py`: link, CSP, SEO and forbidden-string checks (run in CI).

Deploy: `python deploy/cf_deploy.py pages` (see the root README). No trackers, no cookies.

## Waitlist and legal pages (2026-12-23)

- `public/waitlist/`, `public/privacy/`, `public/terms/`: plain no-JS forms post to the API Worker
  (`https://api.claritysources.com/waitlist` and `/waitlist/delete`), which redirects back with `?r=<result>`.
  `assets/form-result.js` shows the message from a fixed list; `_headers` allows `form-action` to the API host only.
- The pages go live together with the Worker flag: `cf_deploy.py all` deploys the Worker before Pages, and
  `verify` fails if the form page is live while the route is off.

## Next: page generator (plan 12.5 #7)

One page per station with a data table, at least 300 words of unique content, a canonical URL,
`noindex,follow` for pages with fewer than 20 rows, source attribution and the "not affiliated with
any government agency" disclaimer, plus the sitemap index. The generator will write into `public/`;
hand-written pages stay as they are.
