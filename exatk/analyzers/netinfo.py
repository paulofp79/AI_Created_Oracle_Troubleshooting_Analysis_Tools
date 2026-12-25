"""Netinfo: addresses, MTU and state of every interface (`ip addr show`), and what changed."""
from __future__ import annotations

import re

from ..parsers import exawatcher as ew
from .base import CRITICAL, INFO, WARNING, Context, Result, SourceFile, clock, each_text, num
from .changes import Tracker

LINK = re.compile(r"^\d+:\s+([^:\s]+):\s+<([^>]*)>(.*)$", re.M)
ADDR = re.compile(r"^\s+inet6?\s+(\S+)(?:.*?scope (\S+))?.*?$", re.M)


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    track = Tracker()
    count: dict[str, dict[int, int]] = {}
    present: dict[str, dict[int, set[str]]] = {}
    for f, text in each_text(files, ctx, res):
        host = ew.host_of(f, text)
        for t, block in ew.blocks(text):
            parts = LINK.split(block)
            if len(parts) < 5:
                continue
            total = 0
            names = present.setdefault(host, {}).setdefault(t, set())
            for name, flags, rest, body in zip(parts[1::4], parts[2::4], parts[3::4], parts[4::4]):
                name = name.split("@")[0]
                names.add(name)
                addresses = sorted(a for a, scope in ADDR.findall(body) if not a.startswith("fe80"))
                total += len(addresses)
                mtu, state = re.search(r"mtu (\d+)", rest), re.search(r"state (\S+)", rest)
                carrier = "up" if "LOWER_UP" in flags.split(",") else "no carrier" if "NO-CARRIER" in flags else "down"
                track.see(host, name, "state", carrier if not state or state.group(1) == "UNKNOWN" else state.group(1).lower() + ("" if carrier == "up" or state.group(1) == "DOWN" else f", {carrier}"), t)
                track.see(host, name, "mtu", mtu.group(1) if mtu else "", t)
                track.see(host, name, "addresses", " ".join(addresses) or "none", t)
                mac = re.search(r"link/\S+ (\S+)", body)
                if mac:
                    track.see(host, name, "mac", mac.group(1), t)
            count.setdefault(host, {})[t] = total
    if not count:
        res.warn("No interfaces found.")
        return res
    for host, s in count.items():
        t = sorted(s)
        res.add("addresses", "IP addresses on the host", "", t, [s[x] for x in t], host=host, headline=len(set(s.values())) > 1)
        every = present[host]
        for name in sorted(set().union(*every.values())):
            gone = [x for x in t if name not in every[x]]
            if gone and len(gone) < len(t):
                res.finding(WARNING, "An interface was missing for a time", f"{name} was not listed in {num(len(gone))} of {num(len(t))} samples, first at {clock(gone[0])}.", "Look in the system log for a driver restart or a bond change.", host, name, t=gone[0])
    for host, name, key, values in track.changed():
        a, b, t = values[-2][0], values[-1][0], values[-1][1]
        if key == "addresses":
            lost, new = sorted(set(a.split()) - set(b.split())), sorted(set(b.split()) - set(a.split()))
            what = "; ".join(x for x in (f"lost {', '.join(lost)}" if lost and lost != ["none"] else "", f"gained {', '.join(new)}" if new and new != ["none"] else "") if x)
            res.finding(WARNING, "IP addresses moved", f"{name} {what} at {clock(t)}." + (f" {len(values) - 1} changes in total." if len(values) > 2 else ""), "A VIP or SCAN address that moves means that clusterware failed over or relocated it. Check the clusterware alert log.", host, name, "addresses", t=t)
        elif key == "state":
            bad = next((v for v in values if "up" != v[0]), values[-1])
            res.finding(CRITICAL, "An interface changed state", f"{name}: " + " → ".join(f"{v} ({clock(x)})" for v, x in values[:6]) + ".", "Check cable, bond and switch port.", host, name, t=bad[1])
        elif key == "mtu":
            res.finding(WARNING, "An MTU changed", f"{name}: from {a} to {b}.", "All nodes and the switch must use the same MTU.", host, name, t=t)
        else:
            res.finding(INFO, "A MAC address changed", f"{name}: from {a} to {b}.", "Normal after a bond failover.", host, name, t=t)
    res.kpi("Interfaces", num(len({(h, i) for h, i, _, _ in track.last()})), f"{num(len(track.changed()))} setting(s) changed")
    track.table(res, "Interfaces", "Interface")
    res.card("chart", "IP addresses on the host", "A change means that a VIP moved.", metrics=["addresses"], height="h260")
    return res
