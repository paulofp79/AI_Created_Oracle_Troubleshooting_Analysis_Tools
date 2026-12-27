"""Connections to the AWR database. A session is one read-only transaction, and nothing is ever committed.

The password lives in the memory of the server, in the login session of the person who typed it. It goes to the
worker process through a pipe, never into a file, the database, a command line or a log."""
from __future__ import annotations

import os
import re
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from importlib import import_module
from typing import Any, Iterator

CALL_TIMEOUT_MS = 180_000          # one round trip to the database
CONNECT_TIMEOUT_S = 15
MODES = ("", "SYSDBA")
RE_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_.:-]{0,253}[A-Za-z0-9])?")
RE_SERVICE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.$#-]{0,127}")
BINDS = ("dbid", "from_ts", "to_ts")


@dataclass(frozen=True)
class Login:
    host: str
    port: int
    service: str
    username: str
    password: str = field(repr=False)
    mode: str = ""

    @property
    def dsn(self) -> str:
        return f"{self.host}:{self.port}/{self.service}"

    def errors(self) -> dict[str, str]:
        bad = {}
        if not RE_HOST.fullmatch(self.host):
            bad["host"] = "a host name or an address"
        if not 1 <= self.port <= 65535:
            bad["port"] = "a number from 1 to 65535"
        if not RE_SERVICE.fullmatch(self.service):
            bad["service"] = "a service name such as awrpdb.example.com"
        if not self.username or len(self.username) > 128 or any(ord(c) < 32 for c in self.username):
            bad["username"] = "the database user"
        if not self.password or len(self.password) > 1024:
            bad["password"] = "the password of the database user"
        if self.mode not in MODES:
            bad["mode"] = "normal or SYSDBA"
        return bad

    def secret(self) -> dict[str, Any]:
        return asdict(self)

    def explain(self, exc: BaseException) -> str:
        """The message of the database in one line, without the password and with a hint for the usual causes."""
        text = " ".join(str(exc).split()) or type(exc).__name__
        if self.password:
            text = text.replace(self.password, "[hidden]")
        for code, hint in HINTS.items():
            if code in text:
                return f"{text[:400].rstrip(chr(46))}. {hint}"
        return text[:500]


HINTS = {
    "ORA-01017": "Check the user, the password and whether the service is the right container.",
    "ORA-00942": "The database user cannot see this view. Grant SELECT_CATALOG_ROLE or SELECT on the DBA_HIST views.",
    "ORA-01031": "The database user lacks a privilege. SELECT_CATALOG_ROLE is enough for these pages.",
    "ORA-12514": "The listener does not know this service name. Check it with: lsnrctl services",
    "DPY-6001": "The listener does not know this service name. Check it with: lsnrctl services",
    "DPY-6005": "Nothing answered at this address. Check host, port and firewall from the server that runs this toolkit.",
    "DPY-4024": "The query took longer than 3 minutes. Choose a shorter period.",
    "DPY-3015": "The account only has an old 10G password verifier. Set its password again in the database.",
    "DPY-3010": "This toolkit connects to Oracle Database 12.1 and later.",
    "ORA-01456": "Queries here run in a read-only transaction.",
}


def driver() -> Any:
    """python-oracledb. The tests put a stand-in here."""
    return import_module(os.environ.get("EXATK_ORACLE_DRIVER") or "oracledb")


@contextmanager
def connect(login: Login) -> Iterator[Any]:
    ora = driver()
    args: dict[str, Any] = {"user": login.username, "password": login.password, "tcp_connect_timeout": CONNECT_TIMEOUT_S,
                            "dsn": ora.makedsn(login.host, login.port, service_name=login.service)}
    if login.mode == "SYSDBA":
        args["mode"] = ora.AUTH_MODE_SYSDBA
    ora.defaults.fetch_lobs = False
    conn = ora.connect(**args)
    try:
        conn.call_timeout = CALL_TIMEOUT_MS
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")        # and one point in time for every query of the run
        yield conn
    finally:
        try:
            conn.rollback()
        finally:
            conn.close()


# ---- a person's own query --------------------------------------------------------------------------
_SKIP = re.compile(r"""--[^\n]*|/\*.*?\*/
    |(?<![\w$\#])n?q'(?:\[.*?\]|\{.*?\}|\(.*?\)|<.*?>|([^\s\[\{\(<]).*?\1)'
    |(?:(?<![\w$\#])n)?'(?:[^']|'')*'|"[^"\n]*" """, re.S | re.I | re.X)


def check_sql(sql: str) -> str:
    """The statement to run, or ValueError. One SELECT or WITH over the AWR views, for one database.

    This stops mistakes early. What keeps the database safe is the read-only transaction and the rights of the
    database user."""
    text = sql.strip()

    def bare(x: str) -> str:
        return _SKIP.sub(lambda m: " " if m[0][:2] in ("--", "/*") else "\0", x).strip()
    code = bare(text)
    while code.endswith((";", "/")) and text.endswith((";", "/")):
        text = text[:-1].rstrip()
        code = bare(text)
    if "'" in code or '"' in code or "/*" in code:
        raise ValueError("A quote or a comment is not closed.")
    low = code.lower()
    if not re.match(r"[\s(]*(select|with)\b", low):
        raise ValueError("Only a query that starts with SELECT or WITH can run here.")
    if ";" in low:
        raise ValueError("Only one statement can run at a time, without PL/SQL.")
    if re.search(r"\bwith\s+(function|procedure)\b", low):
        raise ValueError("Functions and procedures inside WITH are not allowed.")
    if re.search(r"\bfor\s+update\b", low):
        raise ValueError("FOR UPDATE locks rows and is not allowed.")
    binds = set(re.findall(r"(?<![:\w]):([a-z]\w*)", low))
    if "dbid" not in binds:
        raise ValueError("Add a condition with :dbid, so that databases in the repository are not mixed. Example: WHERE sn.dbid = :dbid")
    if binds - set(BINDS):
        raise ValueError(f"Unknown bind :{sorted(binds - set(BINDS))[0]}. Use :dbid, :from_ts and :to_ts.")
    if not re.search(r"\b(?:dba|cdb)_hist_|\bawr_(?:root|pdb|cdb)_", low):
        raise ValueError("The query has to read AWR views, such as DBA_HIST_SNAPSHOT.")
    return text


def used_binds(sql: str) -> set[str]:
    return set(re.findall(r"(?<![:\w]):([a-z]\w*)", _SKIP.sub(" ", sql).lower()))
