#!/usr/bin/env python3
"""Read-only terminal() shape check for a running local API/ingest process.

Username MUST be provided via AIA_TERM_USERNAME or --username (no default).
All stdout/stderr is redacted: username, tokens, security codes, certificate UUIDs.

Typical use (inside the api container; do not echo the username):
  docker exec -i -e AIA_TERM_USERNAME -e CODES aia-local-api-1 \\
    python -B /path/to/terminal-verify.py
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
from pathlib import Path

# When this file lives next to lib/redact.py, prefer the shared implementation.
_LIB = Path(__file__).resolve().parent / "lib" if "__file__" in globals() else None
if _LIB and _LIB.is_dir() and str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))
try:
    from redact import literals_from_env, redact_text  # type: ignore
except Exception:  # pragma: no cover - stdin / copied-into-container fallback
    # Minimal fallback; keep patterns aligned with deploy/scripts/lib/redact.py.
    import re as _re

    def literals_from_env(*extra: str) -> list[str]:
        out: list[str] = []
        for raw in (
            os.environ.get("AIA_TERM_USERNAME", ""),
            os.environ.get("AIA_REDACT_LITERALS", ""),
        ):
            out.extend(x for x in raw.split(",") if x)
        out.extend(x for x in extra if x)
        uniq = list(dict.fromkeys(out))
        uniq.sort(key=len, reverse=True)
        return uniq

    def redact_text(text: str, literals: list[str] | None = None) -> str:
        if not text:
            return text
        if literals is None:
            literals = literals_from_env()
        for lit in literals:
            if lit:
                text = text.replace(lit, "<USER>")
        text = _re.sub(r"(?i)\bbearer\s+[A-Za-z0-9._\-+=/]+", "Bearer <token>", text)
        text = _re.sub(r"(?i)\bauthorization:\s*\S+", "Authorization: <token>", text)
        text = _re.sub(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b", "<token>", text)
        text = _re.sub(r"(://[^:/?#\s]+):([^@/?#\s]+)@", r"://<user>:<token>@", text)
        text = _re.sub(
            r"(?i)\b(access_token|refresh_token|id_token|api[_-]?key|secret|passwd|password|token)\s*[:=]\s*([^\s,;]+)",
            lambda m: f"{m.group(1)}=<token>",
            text,
        )
        text = _re.sub(
            r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b",
            "<uuid>",
            text,
        )
        text = _re.sub(r"\b\d{6}\.(?:SH|SZ|BJ)\b", "<6d>", text)
        return text


class _RedactingStream:
    def __init__(self, inner, literals: list[str]):
        self._inner = inner
        self._literals = literals

    def write(self, s):
        if not isinstance(s, str):
            s = str(s)
        return self._inner.write(redact_text(s, self._literals))

    def flush(self):
        return self._inner.flush()

    def __getattr__(self, name):
        return getattr(self._inner, name)


def _install_redact(literals: list[str]) -> None:
    sys.stdout = _RedactingStream(sys.stdout, literals)  # type: ignore[assignment]
    sys.stderr = _RedactingStream(sys.stderr, literals)  # type: ignore[assignment]


def _require_username(explicit: str | None) -> str:
    name = (explicit or os.environ.get("AIA_TERM_USERNAME", "")).strip()
    if not name:
        raise SystemExit("AIA_TERM_USERNAME or --username is required (no default)")
    return name


def _codes_from(raw: str | None) -> list[str]:
    src = raw if raw is not None else os.environ.get("CODES", "")
    return [c for c in src.split(",") if re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", c)]


def _run_check(username: str, codes: list[str]) -> int:
    # Imports only in check mode so --selftest / --redact-only work without the app.
    from sqlalchemy import create_engine, text
    from app.config import get_settings
    from app.aggregates import service
    from app.aggregates.calendar import market_clock

    settings = get_settings()
    engine = create_engine(
        settings.database_url.get_secret_value(),
        connect_args={"options": "-c default_transaction_read_only=on"},
    )
    bj = dt.timezone(dt.timedelta(hours=8))
    with engine.connect() as conn:
        uid = conn.execute(
            text("select id from app.users where username=:u"),
            {"u": username},
        ).scalar()
        if uid is None:
            print("user_found=false")
            conn.rollback()
            return 2
        acc = conn.execute(
            text(
                "select id from app.accounts where user_id=:u "
                "and archived_at is null order by created_at, id limit 1"
            ),
            {"u": uid},
        ).scalar()
        now = dt.datetime.now(dt.UTC)
        clk = market_clock(conn, now, settings.business.market_rules)
        view = service.terminal(
            conn,
            uid,
            acc,
            clk,
            now,
            "all",
            stale_threshold_s=settings.business.realtime.intervals.effective_stale_threshold_s,
        )
        dumped = view.model_dump()
        print(
            "top_keys_has_stale_threshold_s=",
            "stale_threshold_s" in dumped,
            "value=",
            dumped.get("stale_threshold_s"),
        )
        print(
            "clock trade_date=",
            clk.trade_date,
            "session=",
            clk.session,
            "rows=",
            len(view.rows),
            "data_status=",
            view.data_status,
        )
        row_codes = [r.security_code for r in view.rows]
        if codes:
            print(
                "codes_provided_n=",
                len(codes),
                "set_equal_to_provided=",
                set(row_codes) == set(codes),
            )
        for i, row in enumerate(view.rows):
            quote = row.quote
            quote_t = quote.t.astimezone(bj).strftime("%m-%d %H:%M") if quote else None
            print(
                f"C{i+1}",
                "quote=",
                quote is not None,
                "quote_t_bj=",
                quote_t,
                "data_status=",
                row.data_status,
            )
        conn.rollback()
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only redacted terminal() check. No default username.")
    ap.add_argument("--username", default=None, help="Override AIA_TERM_USERNAME (no default).")
    ap.add_argument("--codes", default=None, help="Comma-separated NNNNNN.SH/SZ/BJ; optional set check.")
    ap.add_argument("--redact-only", action="store_true", help="Filter stdin to stdout and exit.")
    ap.add_argument("--selftest", action="store_true", help="Run redact self-test (no app / no network).")
    args = ap.parse_args(argv)

    # Install stream redaction early, using whatever literals are already known.
    preview = []
    if args.username:
        preview.append(args.username)
    _install_redact(literals_from_env(*preview))

    if args.selftest:
        # Delegate to lib self-test when present; otherwise a tiny local check.
        try:
            from redact import _selftest  # type: ignore

            return _selftest()
        except Exception:
            sample = "alice_example 000001.SZ 12345678-1234-1234-1234-123456789abc token=zzz"
            out = redact_text(sample, literals_from_env("alice_example"))
            assert "alice_example" not in out and "000001.SZ" not in out and "zzz" not in out
            print("selftest_ok")
            return 0

    if args.redact_only:
        sys.stdout.write(redact_text(sys.stdin.read(), literals_from_env(*preview)))
        return 0

    try:
        username = _require_username(args.username)
        # Re-install so the username is included even if it was only in --username.
        _install_redact(literals_from_env(username))
        return _run_check(username, _codes_from(args.codes))
    except SystemExit:
        raise
    except Exception:
        # Do not print exception text or traceback: drivers and application
        # errors may embed parameters or private row values outside known forms.
        print("terminal_check_failed (details suppressed)", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
