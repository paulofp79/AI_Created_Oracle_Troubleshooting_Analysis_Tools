# Exadata Troubleshooting Toolkit

One web application for Exadata problems. Put everything you collected into a **case**: the ExaWatcher bundle of each
node and cell, alert logs, listener logs, cell metrics. The toolkit recognises every file, analyses it in the
background, and shows on one timeline what went wrong and when. It can also read AWR data from a repository database.

**Author:** Paulo Portugal, Oracle XTeam

![Overview of a case with synthetic data](docs/overview.png)

- **Cases** keep the files, results, findings, notes, status and conclusion of one problem. The whole team sees them.
- **27 tools for files** and **4 for AWR**, listed [below](#the-tools). They share one time window: drag across any chart
  and every page of the case follows.
- **Findings** name the host, the time, the measured value, the limit and what to check next.
- **What changed most** compares any time window with the rest of the capture, over every metric of every tool.
- **Report**: a case as one HTML file for a service request. It needs no login and no internet, and prints to PDF.
- Personal logins, roles and an audit log. Light and dark. Nothing is loaded from the internet.

## Install

You need Linux or macOS with **Python 3.11 or later** and a current browser. There is nothing to compile.

1. Get the code and install the Python packages into `.venv`. On Oracle Linux 8 or 9, install Python first:

   ```bash
   sudo dnf install -y python3.11 python3.11-pip
   ```

   ```bash
   ./app.sh install
   ```

2. Create the first login. It becomes an admin, who can add more logins on the Users page.

   ```bash
   ./app.sh set-password yourname
   ```

3. Start the server and open the address it prints, normally <http://127.0.0.1:8079>.

   ```bash
   ./app.sh start
   ```

`./app.sh` also knows `stop`, `restart`, `status`, `logs`, `users` and `run` (foreground).

### Let the team use it

By default the server only answers on the machine it runs on. To open it to the network, create a file `app.env` next to
`app.sh` and restart:

```
EXATK_HOST=0.0.0.0
```

This also turns on HTTPS. The certificate is self-signed, so browsers warn once. Use your own with `EXATK_TLS_CERT` and
`EXATK_TLS_KEY`. If the host has a firewall, open port 8079 for your network.

To start it with the machine, use a systemd unit such as this one, with your own user and path:

```ini
[Unit]
Description=Exadata Troubleshooting Toolkit
After=network.target

[Service]
User=exatk
ExecStart=/opt/exadata-toolkit/app.sh run
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

### Settings

Environment variables, or `KEY=VALUE` lines in `app.env`.

| Setting | Default | Meaning |
|---|---|---|
| `EXATK_HOST` | `127.0.0.1` | Address to listen on. Any other than loopback turns on HTTPS |
| `EXATK_PORT` | `8079` | Port |
| `EXATK_HOME` | `~/.exadata-toolkit` | Database, uploaded files, results and log |
| `EXATK_TLS` | `auto` | `on`, or `off` behind a proxy that does HTTPS |
| `EXATK_TLS_CERT`, `EXATK_TLS_KEY` | self-signed | Your certificate and key (PEM) |
| `EXATK_WORKERS` | CPUs − 1, at most 3 | Analyses at the same time. Each can use several hundred MB of memory |
| `EXATK_IMPORT_DIRS` | none | Folders on the server that users may import from, separated by `:` |
| `EXATK_MAX_UPLOAD_GB` | `4` | Largest upload |
| `EXATK_MAX_UNPACKED_GB` | `20` | Largest size of one unpacked archive |

### Update, back up, move

- **Update:** get the new code, then `./app.sh install` and `./app.sh restart`. The database is updated at start.
- **Back up or move:** stop the server and copy the folder `EXATK_HOME`. It holds everything.

## First steps

There is a synthetic capture with one incident to try. Every name and address in it is invented.

```bash
.venv/bin/python tools/make_sample.py samples/demo
```

Create a case, drop the `.tar.gz` from `samples/demo` on the **Files** tab, and open **Overview** when the analyses are
done. The page **Help** in the toolkit explains how to read the results and lists every limit.

## The tools

Files can be plain or compressed (`.xz`, `.gz`, `.bz2`), alone or in an archive (`.zip`, `.tar`, `.tar.gz`, `.tar.bz2`,
`.tar.xz`). A whole ExaWatcher bundle goes in as it is.

| Group | Tools | Input |
|---|---|---|
| Compute | CPU per core, VMStat, Memory, NUMA, Top, Top by process, Processes, Open files | ExaWatcher `Mpstat`, `Vmstat`, `Meminfo`, `Numa`, `Top`, `TopPid`, `Ps`, `Lsof` |
| | ATP CPU | `CPUManager_*.json`, or the zip with them |
| Storage | Iostat, Disk counters, NFS, ACFS, EDV volumes | ExaWatcher `Iostat`, `Diskinfo`, `Nfsiostat`, `Acfs`, `EdvStat` |
| | Cell I/O | ExaWatcher `ECStatJSON` of the storage cells |
| | Cell metrics | Output of `list metrichistory` from cellcli, exacli or dcli |
| | Flash cache content | CSV of `scripts/extract_flashcache.sh`, or an export of the view `fc_by_object` |
| Network | Netstat, RDS, RoCE ports, Link state, RDMA resources, Interfaces, RoCE audit | ExaWatcher `Netstat`, `RDSinfo`, `Rocestat`, `IBprocs`, `IBCardInfo`, `Netinfo`, `Roceaudit` |
| Logs and CSV | Alert log, Listener | `alert_<instance>.log`, `listener.log` and `log.xml` of databases, ASM, clusterware and listeners |
| | CSV charts | Any CSV or SQL*Plus spool with a heading |
| AWR | AWR, AWR SQL, RAC transfers, AWR query | A database with AWR data, its own or imported |

[samples/README.md](samples/README.md) shows what each input looks like and how to collect it.

### Flash cache content

1. On a database node, as `root`, run `scripts/extract_flashcache.sh -g cell_group -o /tmp/fc_data`. It asks every cell
   through `dcli`, which needs root SSH equivalence, and writes one CSV.
2. Add the CSV to a case. The raw file knows object numbers only.
3. For object names, load the CSV with `sql/flashcache_views.sql` in the database, and add an export of `fc_by_object`.

### AWR repository

![AWR page with synthetic data](docs/awr.png)

Open the tab **AWR repository** of a case and connect to the database that holds the AWR data. The user needs to read the
`DBA_HIST` views, for example with `SELECT_CATALOG_ROLE`. These views need the Oracle Diagnostics Pack licence. The
database must be 12.1 or later; no Oracle client is needed.

- **AWR**: load, waits, active sessions, top SQL, segments, load per day, and a comparison with another period.
- **AWR SQL**: one SQL_ID with its plans, waits, services and history. A click on any SQL_ID opens it.
- **RAC transfers**: blocks sent between instances per snapshot, with an interactive report to download.
- **AWR query**: your own `SELECT` or `WITH`, as a chart and a table.

How the numbers are made:

- Every value is the difference between two snapshots of one instance. An interval with a restart has no value.
- The average wait comes from the counters of `DBA_HIST_SYSTEM_EVENT`, not from `TIME_WAITED` of active session history.
- Transfers go from `INSTANCE` (sender) to `INSTANCE_NUMBER` (receiver). Containers are never added together. A missing
  value is never shown as zero. Up to three routes of every run are compared with SQL that calculates them in the database.
- The time of a transfer is hidden until you say which unit `BLOCK_TIME` has in your release and how you verified it.
- Every result keeps the SQL it came from, with the values it ran with.

The tests run this SQL on a synthetic repository, not on an Oracle database. Compare a few numbers with an AWR report the
first time you use it on a new release.

## Security and privacy

- Everything needs a login. Passwords are stored as scrypt hashes. Everyone with a login opens every case; only its owner
  or an admin can delete it, together with its files and results.
- Uploaded files are stored in `EXATK_HOME`, which only the user running the server can read. They are not encrypted.
- Database passwords stay in memory until you log out or disconnect. They are never written to disk or to a log.
- Queries run in a read-only transaction. What a user of the toolkit can read is decided by the rights of the database user.
- Reports hold host names and log lines. Look at a report before you send it to someone else.
- **Never commit captures, logs or host names to git.** `.gitignore` leaves out the usual ones.

## Coming from the separate tools

Until version 0.4 this repository was a set of HTML pages and Streamlit apps on ports 8079 and 8501 to 8506. They are all
replaced, and only port 8079 is needed. Saved AWR connections are not taken over.

| Before | Now |
|---|---|
| ExaWatcher Workbench, Iostat Analyzer, Netstat Analyzer, VMStat plot | One tool per collector, all in one run |
| RDS Info Analysis with Network Flow | RDS |
| ECS Analysis | Cell I/O |
| Exa Cell Metrics Chart | Cell metrics |
| CPU Charts from ATP files | ATP CPU |
| Alert Log Analyzer, Listener Log Analyzer | Alert log, Listener |
| FlashCache dashboard | Flash cache content |
| Oracle Query CSV Charter | CSV charts, or AWR query |
| AWR Repository Explorer | AWR, AWR SQL and AWR query |
| AWR RAC Transfer Explorer | RAC transfers |
| `startall.sh`, `stopall.sh`, `status.sh` | `app.sh` |

## Add a tool

A tool is one Python module. It gets files and returns metrics, tables and findings; the page is built from that.

1. Write `exatk/analyzers/<kind>.py` with `analyze(files, ctx) -> Result`. `exatk/analyzers/base.py` explains the parts, and
   `meminfo.py` is a short example.
2. Add an entry to `TOOLS` in `exatk/analyzers/__init__.py`.
3. Teach `exatk/ingest/detect.py` to recognise the files.
4. Put limits into `exatk/analyzers/limits.py`, with the reason. They appear on the Help page.

```
app.sh               install, start, stop
exatk/               the server (FastAPI, SQLite)
  api/               addresses the page calls
  analyzers/         one module per tool, and the table of limits
  awr/               connection, queries and the transfer report
  ingest/            recognising files, unpacking archives
  jobs.py worker.py  each analysis runs in its own process
  report.py          the report of a case
static/              the page: plain JavaScript modules, no build step
scripts/ sql/        flash cache collector and views; version bump
tools/make_sample.py the synthetic capture
tests/
```

## Tests

No Oracle database and no internet is needed. The first command installs the test packages.

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
```

```bash
.venv/bin/python -m pytest -q
```

```bash
node --test tests/stats.test.mjs
```

`tests/awr_transfer_browser.cjs` checks the transfer report in a browser. It needs Playwright, and `PYTHON_BIN` set to the
Python of the project.

Apache ECharts 6.1.0 is included in `static/vendor/` with its licence and notice.

## License

Internal Oracle XTeam tool. Contact Paulo Portugal for usage permissions.
