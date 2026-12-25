"""Self-contained, offline AWR transfer report and evidence exports."""
from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

from ..config import STATIC
from .transfer import dataset_csvs, json_default

HERE = Path(__file__).resolve().parent
ECHARTS = STATIC / "vendor" / "echarts-6.1.0.min.js"
# The report runs its own inline script, so it gets a policy of its own: no network, no access to the toolkit.
POLICY = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; "
          "sandbox allow-scripts allow-downloads; frame-ancestors 'self'")


def render_report(dataset: dict[str, Any], sql: str, theme: str = "") -> str:
    """theme: light, dark, or empty for the setting of the reader's computer."""
    payload = json.dumps({"dataset": dataset, "sql": sql}, default=json_default, allow_nan=False).replace("<", "\\u003c")
    # Replace from the template once. Data cannot manufacture a second marker.
    parts = {
        "/* AWR_STYLE */": (HERE / "report.css").read_text(encoding="utf-8"),
        "/* ECHARTS_LIBRARY */": ECHARTS.read_text(encoding="utf-8"),
        "/* AWR_SCRIPT */": (HERE / "report.js").read_text(encoding="utf-8"),
        "AWR_PAYLOAD_JSON": payload,
        "AWR_THEME": theme if theme in ("light", "dark") else "",
    }
    template = (HERE / "report.html").read_text(encoding="utf-8")
    return re.sub("|".join(re.escape(k) for k in parts), lambda m: parts[m[0]], template)


def report_bundle(dataset: dict[str, Any], sql: str) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("awr-rac-transfer.html", render_report(dataset, sql))
        archive.writestr("queries.sql", sql)
        archive.writestr("metadata.json", json.dumps({k: v for k, v in dataset.items() if k != "frames"}, default=json_default, indent=2))
        for name, contents in dataset_csvs(dataset).items():
            archive.writestr(name, contents)
    return output.getvalue()
