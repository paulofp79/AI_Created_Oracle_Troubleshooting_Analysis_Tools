"""Reading AWR data from an Oracle database: its own, or a repository with AWR imported from customers.

oracle.py    connections (read only, password in memory only) and the check of a person's own query
history.py   intervals between snapshots, counters, events, SQL, active session history, segments
transfer.py  RAC block transfers between instances
report.py    the interactive transfer report, one self-contained HTML file"""
