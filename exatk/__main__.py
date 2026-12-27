"""python -m exatk                       start the server (settings from the environment, see exatk/config.py)
python -m exatk set-password [--user NAME] [--role admin|operator]
                                       create a login or change its password (default user: admin);
                                       the first login and 'admin' are admins, others operators
python -m exatk users                  list logins and their roles
python -m exatk delete-user NAME       remove a login (never the last admin)

app.sh wraps these commands.
"""
from __future__ import annotations

import argparse
import getpass
import logging
import sys

import uvicorn

from .auth import check_new_password, check_username, hash_password
from .config import is_loopback, load_settings
from .db import ROLE_ADMIN, ROLE_OPERATOR, ROLES, Database
from .main import create_app
from .tls import TlsError, ensure_self_signed, fingerprint, host_names


def cmd_set_password(user: str, role: str | None = None) -> int:
    settings = load_settings()
    try:
        check_username(user)
    except ValueError as exc:
        print(f"Invalid user name: {exc}", file=sys.stderr)
        return 2
    if sys.stdin.isatty():
        pw = getpass.getpass(f"New password for {user}: ")
        if getpass.getpass("Repeat: ") != pw:
            print("Passwords differ; nothing changed.", file=sys.stderr)
            return 2
    else:
        pw = sys.stdin.readline().rstrip("\n")      # scripted use: password on stdin, never argv
    try:
        check_new_password(pw)
    except ValueError as exc:
        print(f"Password not accepted: {exc}", file=sys.stderr)
        return 2
    db = Database(settings.db_path)
    old_role = db.user_role(user)
    if old_role == ROLE_ADMIN and role == ROLE_OPERATOR and db.count_admins() <= 1:
        db.close()
        print(f"'{user}' is the last admin; make another login admin first.", file=sys.stderr)
        return 2
    new = db.set_user(user, hash_password(pw), role)
    db.audit("cli", "user_created" if new else "password_changed", params={"user": user})
    if not new and role and role != old_role:
        db.audit("cli", "role_changed", params={"user": user, "from": old_role, "to": role})
    final = db.user_role(user)
    db.close()
    print(f"{'Created' if new else 'Updated'} login '{user}' ({final}) in {settings.db_path}")
    return 0


def cmd_users() -> int:
    db = Database(load_settings().db_path)
    rows = db.user_rows()
    print("\n".join(f"{r['username']:<32} {r['role']}" for r in rows) or "(no logins)")
    db.close()
    return 0


def cmd_delete_user(user: str) -> int:
    db = Database(load_settings().db_path)
    if db.user_role(user) == ROLE_ADMIN and db.count_admins() <= 1:
        db.close()
        print(f"'{user}' is the last admin; make another login admin first.", file=sys.stderr)
        return 2
    ok = db.delete_user(user)
    if ok:
        db.audit("cli", "user_deleted", params={"user": user})
    db.close()
    print("Deleted." if ok else f"No login '{user}'.")
    return 0 if ok else 1


def serve() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("exatk")
    settings = load_settings()
    db = Database(settings.db_path)
    users = db.list_users()
    db.close()
    if not users:
        print("No login exists yet. Create the first one (it becomes an admin):\n  ./app.sh set-password", file=sys.stderr)
        return 2
    ssl = {}
    if settings.tls:
        try:
            cert, key = (settings.tls_cert, settings.tls_key) if settings.tls_cert else ensure_self_signed(settings.tls_dir)
        except TlsError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        ssl = {"ssl_certfile": str(cert), "ssl_keyfile": str(key)}
        log.info("HTTPS certificate %s (SHA-256 %s)", cert, fingerprint(cert))
    shown = host_names()[0] if settings.host in ("0.0.0.0", "::") else settings.host
    log.info("open %s://%s:%d", "https" if settings.tls else "http", shown, settings.port)
    if not settings.tls and not is_loopback(settings.host):
        log.warning("EXATK_TLS=off on a network address: only safe behind a reverse proxy that terminates HTTPS")
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="info", access_log=False, **ssl)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m exatk", description="Exadata Troubleshooting Toolkit")
    sub = p.add_subparsers(dest="cmd")
    sp = sub.add_parser("set-password", help="create a login or change its password")
    sp.add_argument("--user", default="admin")
    sp.add_argument("--role", choices=ROLES, help="admin (also manages users) or operator")
    sub.add_parser("users", help="list logins")
    dp = sub.add_parser("delete-user", help="remove a login")
    dp.add_argument("user")
    args = p.parse_args(argv)
    if args.cmd == "set-password":
        return cmd_set_password(args.user, args.role)
    if args.cmd == "users":
        return cmd_users()
    if args.cmd == "delete-user":
        return cmd_delete_user(args.user)
    return serve()


if __name__ == "__main__":
    sys.exit(main())
