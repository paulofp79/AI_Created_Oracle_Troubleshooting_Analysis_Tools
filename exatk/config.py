"""Settings, read once from the environment (app.sh also loads them from app.env).

EXATK_HOME             data directory: database, uploaded files, results (default ~/.exadata-toolkit)
EXATK_HOST             bind address (default 127.0.0.1). Any other address, e.g. 0.0.0.0, turns on HTTPS.
EXATK_PORT             default 8079
EXATK_TLS              auto (default: HTTPS when EXATK_HOST is not loopback) | on | off (behind a TLS proxy)
EXATK_TLS_CERT / _KEY  your certificate and key (PEM); default: a self-signed pair made once in <home>/tls
EXATK_WORKERS          analyses running at the same time (default: CPUs - 1, at most 3)
EXATK_IMPORT_DIRS      folders on the server that users may import from, separated by ':' (default: none)
EXATK_MAX_UPLOAD_GB    largest single upload (default 4)
EXATK_MAX_UNPACKED_GB  largest total size of one unpacked archive (default 20)
"""
from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True)
class Settings:
    home: Path = Path.home() / ".exadata-toolkit"
    host: str = "127.0.0.1"
    port: int = 8079
    tls: bool = False                  # serve HTTPS
    secure_cookies: bool = False       # the browser reaches us over HTTPS (directly or through a proxy)
    tls_cert: Path | None = None
    tls_key: Path | None = None
    workers: int = 2
    import_dirs: tuple[Path, ...] = ()
    max_upload: int = 4 * 1024 ** 3
    max_unpacked: int = 20 * 1024 ** 3
    max_members: int = 20_000          # files in one archive

    @property
    def db_path(self) -> Path:
        return self.home / "toolkit.db"

    @property
    def tls_dir(self) -> Path:
        return self.home / "tls"

    def case_dir(self, case_id: int) -> Path:
        return self.home / "cases" / str(int(case_id))


def _number(name: str, default: str, low: float, high: float) -> float:
    raw = os.environ.get(name, default).strip()
    try:
        value = float(raw)
    except ValueError:
        value = low - 1
    if not low <= value <= high:
        raise SystemExit(f"{name} must be a number from {low:g} to {high:g}, not {raw!r}")
    return value


def load_settings() -> Settings:
    host = os.environ.get("EXATK_HOST", "127.0.0.1").strip()
    exposed = not is_loopback(host)
    mode = os.environ.get("EXATK_TLS", "auto").strip().lower()
    if mode not in ("auto", "on", "off"):
        raise SystemExit(f"EXATK_TLS must be auto, on or off, not {mode!r}")
    cert, key = os.environ.get("EXATK_TLS_CERT"), os.environ.get("EXATK_TLS_KEY")
    if bool(cert) != bool(key):
        raise SystemExit("Set both EXATK_TLS_CERT and EXATK_TLS_KEY, or neither.")
    tls = mode != "off" and (mode == "on" or exposed or bool(cert))
    dirs = tuple(Path(d).expanduser().resolve() for d in os.environ.get("EXATK_IMPORT_DIRS", "").split(":") if d.strip())
    return Settings(
        home=Path(os.environ.get("EXATK_HOME") or Path.home() / ".exadata-toolkit").expanduser(),
        host=host,
        port=int(_number("EXATK_PORT", "8079", 1, 65535)),
        tls=tls,
        secure_cookies=tls or exposed,        # EXATK_TLS=off on a network address means a TLS proxy in front
        tls_cert=Path(cert) if cert else None,
        tls_key=Path(key) if key else None,
        workers=int(_number("EXATK_WORKERS", str(max(1, min(3, (os.cpu_count() or 2) - 1))), 1, 16)),
        import_dirs=dirs,
        max_upload=int(_number("EXATK_MAX_UPLOAD_GB", "4", 0.001, 1000) * 1024 ** 3),
        max_unpacked=int(_number("EXATK_MAX_UNPACKED_GB", "20", 0.001, 10000) * 1024 ** 3),
    )
