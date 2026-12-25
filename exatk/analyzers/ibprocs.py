"""IBprocs: state, speed and firmware of every RDMA port, and connection manager retries."""
from __future__ import annotations

import re

from ..parsers import exawatcher as ew
from .base import CRITICAL, WARNING, Context, Result, SourceFile, clock, each_text, num
from .changes import Tracker

SECTION = re.compile(r"^===(.+?)===\s*$", re.M)
DEVICE = re.compile(r"^Infiniband device '(\S+)' port (\d+) status:\s*$", re.M)
FIELD = re.compile(r"^\s+([\w ]+?):\s+(.*?)\s*$", re.M)


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    track = Tracker()
    speed: dict[tuple[str, str], dict[int, float]] = {}
    cm: dict[tuple[str, str], dict[int, float]] = {}
    down: dict[tuple[str, str], list[int]] = {}
    for f, text in each_text(files, ctx, res):
        host = ew.host_of(f, text)
        for t, block in ew.blocks(text):
            parts = SECTION.split(block)
            for name, body in zip(parts[1::2], parts[2::2]):
                if "cm_rx|tx stats" in name:
                    words = name.split()
                    port = f"{words[0]} port {words[2]}"
                    group = ""
                    for line in body.split("\n"):
                        w = line.split()
                        if w and w[0].startswith("cm_"):
                            group, w = w[0].rstrip(":"), w[1:]
                        nums = [x for x in w if x.isdigit()]
                        if group and nums:
                            cm.setdefault((host, f"{port} {group}"), {})[t] = sum(map(float, nums))
                elif "ibstatus" in name:
                    d = DEVICE.split(body)
                    for dev, no, info in zip(d[1::3], d[2::3], d[3::3]):
                        port, fields = f"{dev} port {no}", dict(FIELD.findall(info))
                        for k in ("state", "phys state", "rate", "link_layer"):
                            if k in fields:
                                track.see(host, port, k, fields[k], t)
                        up = "ACTIVE" in fields.get("state", "") and "LinkUp" in fields.get("phys state", "")
                        m = re.match(r"[\d.]+", fields.get("rate", ""))
                        speed.setdefault((host, port), {})[t] = float(m.group()) if m and up else 0.0
                        if not up:
                            down.setdefault((host, port), []).append(t)
                elif "ibv_devinfo" in name:
                    for part in re.split(r"^hca_id:", body, flags=re.M)[1:]:
                        fields = dict(FIELD.findall(part))
                        for k in ("fw_ver", "active_mtu"):
                            if k in fields:
                                track.see(host, part.split()[0], k, fields[k], t)
    if not speed:
        res.warn("No port state found.")
        return res
    for (host, port), s in speed.items():
        t = sorted(s)
        res.add("speed", "Link speed (0 = not up)", "Gbps", t, [s[x] for x in t], port, host, headline=(host, port) in down)
    for (host, key), s in cm.items():
        t = sorted(s)
        if any(s.values()):
            res.add("cm", "Connection manager events", "per interval", t, [s[x] for x in t], key, host, floor=50)
    for (host, port), ts in down.items():
        n = len(speed[(host, port)])
        always = len(ts) == n
        res.finding(CRITICAL, "An RDMA port was not up", f"{port} was down in {num(len(ts))} of {num(n)} samples, first at {clock(min(ts))}.", "Never up in this capture: is it cabled and meant to be used?" if always else "Check cable, transceiver and switch port, and the system log for the same time.", host, port, "speed", t=min(ts))
    for host, port, key, values in track.changed():
        if key in ("state", "phys state"):
            continue
        a, b = values[-2][0], values[-1][0]
        res.finding(CRITICAL if key == "rate" else WARNING, f"{'Link speed' if key == 'rate' else key} changed", f"{port}: from {a} to {b}.", "A link that comes up at a lower speed points to a cable or a transceiver." if key == "rate" else "", host, port, t=values[-1][1])
    slow = {}
    for (host, port), s in speed.items():
        slow.setdefault(host, {})[port] = max(s.values())
    for host, ports in slow.items():
        best = max(ports.values())
        for port, v in ports.items():
            if 0 < v < best:
                res.finding(WARNING, "A port runs slower than the others", f"{port} runs at {num(v)} Gbps, others at {num(best)} Gbps.", "Compare cable, transceiver and switch port settings.", host, port, "speed", t=min(speed[(host, port)]))
    res.kpi("Ports", num(len(speed)), f"{num(len(down))} not up at some time" if down else "all up in every sample", "critical" if down else "")
    track.table(res, "Ports and adapters", "Port or adapter")
    res.card("chart", "Link speed and connection events", "", metrics=["speed", "cm"], height="h260")
    return res
