# Runner test — NOAA GHCN-Daily

Status: **PENDING**. A source is accepted only after a fetch succeeds from a
GitHub Actions runner (plan §2.3 rule 2, §12.5 #8: test the upstream agency
URL, not a data.gov catalog page).

## TODO
- [ ] Run `etl/fetch.py` on a GitHub Actions runner (`workflow_dispatch` on
      `.github/workflows/etl.yml`).
- [ ] Record the run ID and result below.
- [ ] Confirm the fetch hits the upstream agency URL directly.
- [ ] If 403/429 or cloud-IP block: record it and switch to the bulk download
      endpoint listed in `source.yaml`.

## Results

| Date (UTC) | Run ID | Endpoint | HTTP | Rows | Notes |
|---|---|---|---|---|---|
| TODO | TODO | NCEI Access API | TODO | TODO | TODO |
