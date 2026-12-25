-- D1 serving table for the nightly ETL (plan §3.1, §3.3).
--
-- etl/publish.py executes this file to create the one table of data/snapshot/snapshot.sqlite and
-- writes data/publish/d1_apply.sql (batched upserts in the shape of the UPSERT TEMPLATE below,
-- then deletes) against it, so the snapshot and D1 share one schema by construction.
-- Apply once with:
--   npx --yes wrangler@4.177.0 d1 execute <DATABASE> --file etl/sql/d1_weather.sql --remote
-- Column names are identical to the normalized rows (etl/transform.py); never rename one side alone.
-- user_version 1 = this layout (etl/publish.py sets it on every snapshot it builds).

CREATE TABLE IF NOT EXISTS weather_daily (
    station_id  TEXT NOT NULL,             -- GHCN station id, U.S. stations only (US...)
    date        TEXT NOT NULL,             -- source date, YYYY-MM-DD
    tmax_c      REAL,                      -- daily maximum, deg C: derived (raw tenths / 10)
    tmin_c      REAL,                      -- daily minimum, deg C: derived (raw tenths / 10)
    prcp_mm     REAL,                      -- daily precipitation, mm: derived (raw tenths / 10)
    attributes  JSON NOT NULL,             -- source flags and other elements, one compact JSON object
    PRIMARY KEY (station_id, date)
);

-- The API queries by date (ranges, latest day).
CREATE INDEX IF NOT EXISTS weather_daily_date_idx ON weather_daily (date);
-- Lookups by station alone. The primary key already serves station-prefix queries; this is the
-- explicit station index.
CREATE INDEX IF NOT EXISTS weather_daily_station_idx ON weather_daily (station_id);

-- UPSERT TEMPLATE BEGIN
-- The ONE upsert statement every published row goes through. It is a template on purpose: this
-- file has to stay runnable as a whole (wrangler d1 execute --file), and an INSERT without
-- values is not. etl/publish.py generates the real multi-row statements from this shape;
-- etl/tests/test_publish.py keeps the two equal.
-- INSERT INTO weather_daily (station_id, date, tmax_c, tmin_c, prcp_mm, attributes) VALUES (...)
-- ON CONFLICT(station_id, date) DO UPDATE SET
--     tmax_c = excluded.tmax_c,
--     tmin_c = excluded.tmin_c,
--     prcp_mm = excluded.prcp_mm,
--     attributes = excluded.attributes
-- UPSERT TEMPLATE END
--
-- Deletes (rows of the previous snapshot the candidate no longer has) are batched as:
--   DELETE FROM weather_daily WHERE (station_id, date) IN (('USW00094728', '2026-12-01'), ...);
