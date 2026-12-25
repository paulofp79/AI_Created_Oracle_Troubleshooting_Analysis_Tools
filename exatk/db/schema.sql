-- Schema version 1. Passwords exist only as scrypt hashes; database passwords are never stored.
CREATE TABLE IF NOT EXISTS users (
  username      TEXT PRIMARY KEY,
  password_hash TEXT NOT NULL,
  role          TEXT NOT NULL DEFAULT 'operator',   -- admin: also manages users and deletes any case
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cases (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,     -- a deleted case's number is never used again
  title       TEXT NOT NULL,
  system      TEXT NOT NULL DEFAULT '',
  sr          TEXT NOT NULL DEFAULT '',
  status      TEXT NOT NULL DEFAULT 'open',          -- open | waiting | resolved
  tags_json   TEXT NOT NULL DEFAULT '[]',
  description TEXT NOT NULL DEFAULT '',
  conclusion  TEXT NOT NULL DEFAULT '',
  owner       TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS cases_updated ON cases(updated_at);

CREATE TABLE IF NOT EXISTS notes (
  id         INTEGER PRIMARY KEY,
  case_id    INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  author     TEXT NOT NULL,
  body       TEXT NOT NULL,
  t_from     INTEGER,                                -- the moment or window the note is about (epoch ms, source clock)
  t_to       INTEGER,
  page       TEXT,                                   -- the tool page it was written on
  created_at TEXT NOT NULL,
  edited_at  TEXT
);
CREATE INDEX IF NOT EXISTS notes_case ON notes(case_id, id);

CREATE TABLE IF NOT EXISTS files (
  id          INTEGER PRIMARY KEY,
  case_id     INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  name        TEXT NOT NULL,                         -- name, with the folder inside the archive it came from
  archive     TEXT,
  kind        TEXT NOT NULL,                         -- tool that reads it, or 'unknown'
  host        TEXT NOT NULL DEFAULT '',
  size        INTEGER NOT NULL,
  sha256      TEXT NOT NULL,
  stored      TEXT NOT NULL,                         -- file name under cases/<id>/files
  meta_json   TEXT NOT NULL DEFAULT '{}',
  uploaded_by TEXT NOT NULL,
  uploaded_at TEXT NOT NULL,
  UNIQUE (case_id, sha256, name)
);

CREATE TABLE IF NOT EXISTS runs (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id      INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  kind         TEXT NOT NULL,
  status       TEXT NOT NULL,                        -- queued | running | ok | failed | cancelled | interrupted
  current      INTEGER NOT NULL DEFAULT 0,           -- 1: the result shown for this tool
  params_json  TEXT NOT NULL DEFAULT '{}',
  files        INTEGER NOT NULL DEFAULT 0,
  done         INTEGER NOT NULL DEFAULT 0,
  message      TEXT,
  summary_json TEXT,
  created_by   TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  started_at   TEXT,
  ended_at     TEXT
);
CREATE INDEX IF NOT EXISTS runs_case ON runs(case_id, kind);

CREATE TABLE IF NOT EXISTS findings (
  id             INTEGER PRIMARY KEY,
  case_id        INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  run_id         INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  kind           TEXT NOT NULL,
  severity       TEXT NOT NULL,                      -- critical | warning | info
  title          TEXT NOT NULL,
  detail         TEXT NOT NULL,
  advice         TEXT NOT NULL DEFAULT '',
  host           TEXT NOT NULL DEFAULT '',
  entity         TEXT NOT NULL DEFAULT '',
  metric         TEXT NOT NULL DEFAULT '',
  t_from         INTEGER,
  t_to           INTEGER,
  spans_json     TEXT NOT NULL DEFAULT '[]',
  mark           TEXT,                               -- cause | ignore
  marked_by      TEXT
);
CREATE INDEX IF NOT EXISTS findings_case ON findings(case_id);
CREATE INDEX IF NOT EXISTS findings_run ON findings(run_id);

CREATE TABLE IF NOT EXISTS awr_connections (
  id         INTEGER PRIMARY KEY,
  owner      TEXT NOT NULL,
  name       TEXT NOT NULL,
  dsn        TEXT NOT NULL,
  username   TEXT NOT NULL,
  mode       TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL,
  UNIQUE (owner, name)
);

CREATE TABLE IF NOT EXISTS audit_log (
  id          INTEGER PRIMARY KEY,
  ts          TEXT NOT NULL,
  actor       TEXT NOT NULL,
  action      TEXT NOT NULL,
  case_id     INTEGER,
  params_json TEXT
);
