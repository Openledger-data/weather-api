-- Waitlist schema (D1 = SQLite). Applied idempotently by deploy/cf_deploy.py d1 and by the Worker tests.
-- Rows are emails only: no IP addresses, user agents or referrers are ever stored (see /privacy).
-- status: 'pending' = not yet confirmed by double opt-in (confirmation mail is not built yet), 'confirmed'.
CREATE TABLE IF NOT EXISTS waitlist (
  email      TEXT PRIMARY KEY,
  status     TEXT NOT NULL DEFAULT 'pending',
  created_at TEXT NOT NULL,
  source     TEXT
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS waitlist_created_at ON waitlist (created_at);
