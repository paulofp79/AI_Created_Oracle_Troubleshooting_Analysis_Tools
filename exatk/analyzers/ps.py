"""Ps: process counts, blocked processes and what they wait on, memory growth."""
from __future__ import annotations

import numpy as np

from ..parsers import exawatcher as ew
from .base import WARNING, Context, Result, SourceFile, Span, duration, each_text, num
from .limits import crit, warn

STATE = {"D": "Uninterruptible (D)", "R": "Running (R)", "S": "Sleeping (S)", "Z": "Zombie (Z)", "I": "Idle kernel thread (I)", "T": "Stopped (T)", "t": "Traced (t)"}
WIDE = {"WIDE-WCHAN-COLUMN": "WCHAN", "RUSER": "USER", "UID": "USER"}


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    count: dict[tuple[str, str, str], dict[int, float]] = {}
    memory: dict[tuple[str, str], dict[int, float]] = {}
    times: dict[str, set[int]] = {}
    waiting: dict[tuple[str, str, str], list] = {}
    seen_d: dict[tuple[str, str], list] = {}
    stuck: list[tuple] = []
    parents: dict[tuple[str, str], list] = {}
    program = ew.program
    for f, text in each_text(files, ctx, res):
        host = ew.host_of(f, text)
        for t, block in ew.blocks(text):
            lines = block.split("\n")
            start = next((i for i, x in enumerate(lines) if " PID" in x and "CMD" in x), None)
            if start is None:
                continue
            names = [WIDE.get(x, x) for x in lines[start].split()]
            last = len(names) - 1
            col = {n: i for i, n in enumerate(names)}
            if "PID" not in col or "S" not in col:
                continue
            s_, u_, p_, pp_, w_, r_ = (col.get(x, -1) for x in ("S", "USER", "PID", "PPID", "WCHAN", "RSS"))
            states: dict[str, int] = {}
            users: dict[str, int] = {}
            progs: dict[str, int] = {}
            rss: dict[str, float] = {}
            cmds: dict[str, str] = {}
            zombies = []
            for line in lines[start + 1:]:
                w = line.split(None, last)
                if len(w) <= last or not w[p_].isdigit():
                    continue
                st, user, cmd = w[s_], w[u_], w[last]
                states[st] = states.get(st, 0) + 1
                users[user] = users.get(user, 0) + 1
                name = program(cmd)
                progs[name] = progs.get(name, 0) + 1
                if r_ >= 0 and w[r_].isdigit():
                    rss[name] = rss.get(name, 0) + int(w[r_])
                if st == "D":
                    wait = w[w_] if w_ >= 0 else "?"
                    x = waiting.setdefault((host, name, wait), [0, t, t])
                    x[0] += 1
                    x[2] = t
                    seen_d.setdefault((host, w[p_]), []).append((t, cmd, wait))
                elif st == "Z" and pp_ >= 0:
                    zombies.append((w[pp_], cmd))
                if pp_ >= 0:
                    cmds[w[p_]] = cmd
            if not states:
                continue
            times.setdefault(host, set()).add(t)
            for ppid, _ in zombies:
                z = parents.setdefault((host, cmds.get(ppid, f"PID {ppid}")[:120]), [0, t])
                z[0], z[1] = z[0] + 1, t
            for key, src in (("state", states), ("user", users), ("program", progs)):
                for k, n in src.items():
                    count.setdefault((host, key, k), {})[t] = n
            for k, n in rss.items():
                memory.setdefault((host, k), {})[t] = n
    if not times:
        res.warn("No ps output found.")
        return res
    for host, ts in times.items():
        at = np.array(sorted(ts))

        def put(metric: str, label: str, unit: str, name: str, src: dict[int, float], scale: float = 1, floor: float = 0, headline: bool = False) -> None:
            res.add(metric, label, unit, at, [src.get(int(t), 0) * scale for t in at], name, host, headline, floor)
        for (h, key, k), src in count.items():
            if h == host and key == "state":
                put("state", "Processes by state", "processes", STATE.get(k, k), src, floor=5)
        put("total", "Processes", "processes", "", {int(t): sum(s.get(int(t), 0) for (h, key, _), s in count.items() if h == host and key == "state") for t in at}, floor=50, headline=True)
        d = count.get((host, "state", "D"), {})
        put("blocked", "Uninterruptible (D)", "processes", "", d, floor=2)
        put("zombie", "Zombie (Z)", "processes", "", count.get((host, "state", "Z"), {}), floor=5)
        for key, label, n in (("user", "Processes by user", 15), ("program", "Processes by program", 40)):
            top = sorted(((max(s.values()), k, s) for (h, kk, k), s in count.items() if h == host and kk == key), key=lambda x: -x[0])[:n]
            for _, k, s in top:
                put(key, label, "processes", k, s, floor=10)
        for _, k, s in sorted(((max(s.values()), k, s) for (h, k), s in memory.items() if h == host), key=lambda x: -x[0])[:25]:
            put("rss", "Resident memory by program", "GiB", k, s, 1 / 1024 ** 2, floor=1)
        total = res.of("total", host)[0]
        res.kpi(f"Processes {host}".strip(), num(float(np.nanmedian(total.v))), f"{num(float(np.nanmin(total.v)))} to {num(float(np.nanmax(total.v)))}")
        lead = max(res.of("program", host), key=lambda s: float(np.nanmax(s.v) - np.nanmedian(s.v)), default=None)
        base = float(np.nanmedian(total.v))
        if lead is not None and np.nanmax(total.v) > base * 1.5 and np.nanmax(total.v) - base > 500:
            k = int(np.nanargmax(total.v))
            res.finding(WARNING, "Many more processes than usual", f"There were {num(float(total.v[k]))} processes, against {num(base)} normally. Most of the growth is {lead.entity}: {num(float(np.nanmedian(lead.v)))} normally, {num(float(np.nanmax(lead.v)))} at most.",
                        "A connection storm or an unusual degree of parallelism. The Listener log shows where new connections came from.", host, metric="total", t=int(total.t[k]))
        z = sorted(((n, c) for (h, c), (n, _) in parents.items() if h == host), reverse=True)
        res.check("zombie", "Many zombie processes", warn("ps.zombie"), None, "The parent process does not collect its ended children.", series=res.of("zombie", host),
                  note=f"Most often the parent was {z[0][1][:80]}." if z else "")
    res.check("blocked", "Processes stuck in uninterruptible wait", warn("ps.blocked"), crit("ps.blocked"), "The table below names the processes and the kernel function they wait in: nfs_ or rpc_ is NFS, blk_ or io_schedule is a disk, ofs_ is ACFS.", min_samples=2)
    for (host, pid), seen in sorted(seen_d.items()):
        at = np.array(sorted(times[host]))
        pos = np.unique(np.searchsorted(at, [x[0] for x in seen]))
        for run in np.split(pos, np.flatnonzero(np.diff(pos) > 1) + 1):         # samples directly after each other
            if len(run) >= 3 and at[run[-1]] - at[run[0]] >= 600_000:
                stuck.append((int(at[run[-1]] - at[run[0]]), host, pid, int(at[run[0]]), int(at[run[-1]]), len(run), *seen[-1][1:]))
    for host in sorted({x[1] for x in stuck}):
        mine = sorted((x for x in stuck if x[1] == host), reverse=True)
        ms, _, pid, _, _, n, cmd, wait = mine[0]
        others = sorted({x[2] for x in mine[1:]} - {pid}, key=int)
        res.finding(WARNING, "A process did not come back from a wait", f"PID {pid} ({cmd[:80]}) was uninterruptible in {n} samples in a row, for {duration(ms)}, waiting in {wait}."
                    + (f" So were {len(others)} other(s): PID {', '.join(others[:8])}." if others else ""),
                    "It cannot be killed while it waits. Find the I/O that does not return.", host, metric="blocked", spans=[Span(x[3], x[4], x[5], x[3]) for x in mine])
    res.card("chart", "Processes", "", metrics=["program", "user", "state"])
    res.card("chart", "Resident memory", "Shared memory is counted once for every process that touched it, so oracle programs look larger than they are. The change over time is what counts.", metrics=["rss"])
    rows = sorted(([h, name, wait, n, a, b] for (h, name, wait), (n, a, b) in waiting.items()), key=lambda r: -r[3])
    res.table("waits", "Blocked processes (state D)", [("host", "Host"), ("program", "Program"), ("wchan", "Waiting in", "code"), ("n", "Times seen", "int"), ("first", "First", "time"), ("last", "Last", "time")], rows[:1000], "Seen in uninterruptible wait when ps ran. Once or twice is normal.", fixed=True)
    return res
