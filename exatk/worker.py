"""One analysis in its own process: `python -m exatk.worker <spec.json>`.

A separate process gives its memory back when it ends, can be stopped, and cannot take the server down with it.
It talks to the server through stdout, one JSON object per line, and writes the result to the folder in the spec."""
from __future__ import annotations

import json
import os
import sys
import traceback
from pathlib import Path


def say(**message: object) -> None:
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def main(spec_path: str) -> int:
    from .analyzers import tool
    from .analyzers.base import Context, SourceFile
    from .store import write_result
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    files = [SourceFile(Path(f["path"]), f["name"], f.get("host", ""), f.get("meta") or {}) for f in spec["files"]]
    login = None
    if spec.get("login"):                       # through the pipe, so that the password is never on disk
        from .awr.oracle import Login
        login = Login(**json.loads(sys.stdin.readline()))
    ctx = Context(login=login, params=spec.get("params") or {}, cpus=spec.get("cpus") or {}, kinds=set(spec.get("kinds") or ()),
                  report=lambda done, name: say(done=done, file=name))
    try:
        os.nice(5)
        result = tool(spec["kind"]).run(files, ctx)
        out = Path(spec["out"])
        meta = write_result(out, result)
        (out / "findings.json").write_text(json.dumps(result.findings), encoding="utf-8")
        say(ok=True, summary={"start": meta["start"], "end": meta["end"], "hosts": meta["hosts"], "series": len(meta["series"]),
                              "warnings": len(meta["warnings"]), "kpis": meta["kpis"][:8]})
        return 0
    except Exception as exc:                    # the message goes to the person, the trace to the log
        trace = traceback.format_exc()
        sys.stderr.write(trace.replace(login.password, "[hidden]") if login else trace)
        say(ok=False, error=login.explain(exc) if login else f"{type(exc).__name__}: {exc}"[:500])
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
