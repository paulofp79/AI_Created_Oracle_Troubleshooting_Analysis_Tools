# Exadata Troubleshooting Toolkit

- Server: `exatk/` (FastAPI, SQLite). Interface: `static/` (plain JavaScript modules, no build step, no CDN).
- Every change that a user can see bumps the version: `scripts/bump-version.sh patch|minor|major`.
- Tests: `.venv/bin/python -m pytest -q`. No Oracle database or internet is needed.
- A new tool is one module in `exatk/analyzers/` plus an entry in `exatk/analyzers/__init__.py` and a rule in
  `exatk/ingest/detect.py`. See `exatk/analyzers/base.py`.
- Limits live in `exatk/analyzers/limits.py` only.
- Never commit real captures, logs, host names or addresses. Use `tools/make_sample.py` for sample data.
- Text read from files goes into the page as text (`h()` in `static/js/ui.js`), never as HTML.
