# ETL runbook: validate + publish

The nightly job is two steps. Nothing below is scheduled yet: the token cannot edit
`.github/workflows`, so the owner adds the step YAML to `etl.yml` by hand.

## Stage order

```
python etl/fetch.py                       # one NOAA request, writes data/raw/ghcn_daily_<...>.json
python etl/transform.py                   # data/normalized/normalized.jsonl
python etl/validate.py --raw <raw file printed by fetch> \
                       --normalized data/normalized/normalized.jsonl   # six gates, data/validate_report.json
python etl/publish.py                     # dry-run: snapshot + diff plan, no remote call
```

`publish.py` is dry-run by default. It refuses to produce a plan unless the validate report
exists, is not older than its inputs, says PASS and every recorded sha256 still matches.
A refused run writes `status/freshness.json` with `stale: true` and nothing else.

## Step YAML to add to `.github/workflows/etl.yml` (owner action)

```yaml
      - name: Validate (six gates)
        run: |
          python etl/validate.py \
            --raw "${{ steps.fetch.outputs.raw_file }}" \
            --normalized data/normalized/normalized.jsonl

      - name: Publish (dry-run: snapshot, diff plan, status files; no remote call)
        run: python etl/publish.py

      - name: Heartbeat (commit the status files)
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git add status/last_run.json status/freshness.json
          git commit -m "publish: ${{ github.run_id }}" || echo "no status change"
          git push
```

`steps.fetch.outputs.raw_file` is illustrative: wire it to whatever `fetch.py` prints today
(`OK wrote N rows -> data/raw/...`) or pass the file name through a step output. The first two
steps of `etl.yml` (fetch, transform) already exist and are not changed.

## What the publish step needs

Today (dry-run): no secrets and no extra environment variables.

Later, when a real transport is enabled (owner decision, not built): these names are the ones
the transports are expected to read. None of them exists in the workflow today.

| Name | Used for | Kind |
| --- | --- | --- |
| `CLOUDFLARE_ACCOUNT_ID` | R2 + D1 | secret |
| `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET` | R2 put of `snapshot/*` | secret |
| `CLOUDFLARE_API_TOKEN`, `D1_DATABASE_ID` | D1 execute of `data/publish/d1_apply.sql` | secret |
| `HEALTHCHECKS_PING_URL` | Healthchecks ping after a published run | secret |
| `GITHUB_TOKEN` | issue on a refused run (default token with `issues: write`) | built-in |

## Enable path (owner-gated)

1. Review the dry-run plan of a real run: `data/publish/plan.json`, `d1_apply.sql`, `snapshot_meta.json`.
2. Decide the D1 binding name in `worker/wrangler.toml` and the R2 bucket; `etl/publish.py` records
   the binding as `DB` until then.
3. Implement the real `Transports` adapters (R2, D1, Healthchecks, GitHub issue, heartbeat commit)
   and a CLI switch that selects them. Until that switch exists no run can make a remote call.
4. Add the step YAML above, run it manually on the branch, then enable the schedule.
