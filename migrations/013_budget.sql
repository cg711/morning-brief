CREATE TABLE budget_jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  for_date TEXT NOT NULL,
  created_at TEXT NOT NULL,
  snapshot_json TEXT,
  unit_factor REAL NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('queued', 'claimed', 'speaking', 'published', 'failed', 'missed')),
  claimed_at TEXT,
  claim_attempts INTEGER NOT NULL DEFAULT 0,
  render_attempts INTEGER NOT NULL DEFAULT 0,
  report_json TEXT,
  problems TEXT,
  audio_bytes INTEGER,
  duration_s REAL,
  published_at TEXT,
  updated_at TEXT NOT NULL
);
CREATE INDEX budget_jobs_date ON budget_jobs(for_date, status);
