"""Private local evidence for one live minute-bar request."""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import os
import re
import stat
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from urllib.parse import unquote

from app.ingest import egress
from app.ingest.daily_lists import DailyHaltError, response_signal

# Keep the text aliases and escape limit aligned with the SE1 receipt (PR #590).
_SENSITIVE_FIELD = re.compile(
    r"authorization|secret|licen[cs]e|(?:api|access)[_-]?key|token|"
    r"certificate|cert|account|password|private[_-]?key|credential|账号|证书",
    re.IGNORECASE,
)
_TEXT_MEMBER = re.compile(
    r"""(?<![\w-])([\w-]++(?:[ \t]+id\b)?)(?:\\?["'])?\s*[:=]""", re.IGNORECASE
)
_QUOTED_TEXT = re.compile(r'("(?:[^"\\]++|\\.)*+")(?:\s*([:=]))?')
_TEXT_ESCAPE = re.compile(
    r"\\(?:u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|x[0-9a-fA-F]{2}|.)", re.DOTALL
)


class MinuteAuditError(DailyHaltError):
    """A local evidence failure never authorizes another send."""


def _private_directory() -> Path:
    path = Path(os.environ.get("AIA_MINUTE_AUDIT_DIR", "/run/aia/state/minute-bars-audit"))
    markers = (parent / ".git" for parent in (path, *path.parents))
    in_checkout = any(marker.is_file() or (marker / "HEAD").is_file() for marker in markers)
    if (
        not path.is_absolute()
        or path.resolve() != path
        or in_checkout
        or path.is_relative_to(Path(__file__).resolve().parents[2])
    ):
        raise MinuteAuditError("minute audit requires a private directory outside the checkout")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise MinuteAuditError("minute audit directory must be owned by the caller and mode 0700")
    return path


def _persist(path: Path, payload: bytes, *, create_only: bool = False) -> None:
    # A crash leaves either the previous complete record or its complete replacement.
    fd, temporary = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if create_only:
            os.link(temporary, path)
        else:
            os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _anonymous_subject(directory: Path, code: str) -> str:
    # Publish a complete key atomically, including when two CLI invocations start together.
    key_path = directory / ".subject-key"
    if not key_path.exists():
        with suppress(FileExistsError):
            _persist(key_path, os.urandom(32), create_only=True)
    info = key_path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise MinuteAuditError("invalid private minute audit key")
    key = key_path.read_bytes()
    if len(key) != 32:
        raise MinuteAuditError("invalid private minute audit key")
    return hmac.digest(key, code.encode(), "sha256").hex()[:24]


def _decode_text_escape(match: re.Match[str]) -> str:
    escape = match[0][1:]
    if len(escape) > 1:
        codepoint = int(escape[1:], 16)
        return chr(codepoint) if codepoint <= 0x10FFFF else ""
    return {"n": "\n", "t": "\t", "r": "\r"}.get(escape, escape)


def _has_sensitive_member(text: str) -> bool:
    return any(_SENSITIVE_FIELD.search(match[1]) for match in _TEXT_MEMBER.finditer(text))


def _mentions_secret(text: str, secret: str) -> bool:
    return bool(secret and secret.casefold() in text.casefold())


def _sensitive_text(text: str, secret: str) -> bool:
    if "\x00" in text or _has_sensitive_member(text) or _mentions_secret(text, secret):
        return True
    # Inspect strings individually so repeated keys and embedded text are not lost.
    for match in _QUOTED_TEXT.finditer(text):
        token, separator = match.groups()
        if "\\" in token:
            try:
                token = json.loads(token)
            except ValueError:
                if separator:
                    return True
                continue
            if _mentions_secret(unquote(token), secret):
                return True
        if separator and _SENSITIVE_FIELD.search(token):
            return True
    for _ in range(3):
        if "\\" not in text and "%" not in text:
            break
        decoded = unquote(_TEXT_ESCAPE.sub(_decode_text_escape, text))
        if decoded == text:
            break
        # Combine separately escaped surrogate pairs before matching the credential.
        text = decoded.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
        if _mentions_secret(text, secret) or _has_sensitive_member(text):
            return True
    return False


def _sensitive_payload(raw: bytes, secret: str) -> bool:
    return bool(secret and secret.encode() in raw) or _sensitive_text(
        raw.decode(json.detect_encoding(raw), errors="replace"), secret,
    )


class MinuteRequest:
    def __init__(self, directory: Path, code: str) -> None:
        self.request_id = uuid.uuid4().hex
        self.directory = directory
        self.retention_error: str | None = None
        self.fields: dict[str, object] = {
            "request_id": self.request_id,
            "subject_ref": _anonymous_subject(directory, code),
            "started_at": dt.datetime.now(dt.UTC).isoformat(),
            "lease_ref": None,
            "delivery": "not_sent",
            "http_status": None,
            "business_code": None,
            "signal": None,
            "source_rows": None,
            "accepted": None,
            "rejected": None,
            "written": 0,
            "body_file": None,
            "body_sha256": None,
            "exception": None,
        }

    def save(self, outcome: str, **fields: object) -> None:
        self.fields.update(fields, outcome=outcome, updated_at=dt.datetime.now(dt.UTC).isoformat())
        try:
            _persist(self.directory / (self.request_id + ".json"), json.dumps(self.fields).encode())
        except OSError:
            raise MinuteAuditError(
                "minute audit record unavailable; do not retry the request"
            ) from None

    def retain(self, status: int, payload: bytes, secret: str) -> None:
        """Persist the bounded entity before decoding. Let egress finish its own settlement."""
        self.fields.update(http_status=status, delivery="response_received")
        try:
            if _sensitive_payload(payload, secret):
                self.save("credential_echo_rejected")
                self.retention_error = "minute audit rejected a credential echo; do not retry"
                return
            name = self.request_id + ".body"
            _persist(self.directory / name, payload)
            self.save(
                "response_retained", body_file=name, body_sha256=hashlib.sha256(payload).hexdigest()
            )
        except MinuteAuditError as exc:
            self.retention_error = str(exc)
        except Exception:  # noqa: BLE001 - finish egress settlement even if local evidence fails
            self.retention_error = "minute response retention failed after egress; do not retry"

    def received(self, result: egress.EgressResult) -> None:
        _, business_code = response_signal(result.status, result.body)
        self.fields.update(
            delivery="response_received" if result.status else "unconfirmed",
            http_status=result.status or None,
            signal=result.signal.value,
            business_code=business_code,
            source_rows=len(result.body) if isinstance(result.body, list) else None,
        )
        if self.retention_error is not None:
            raise MinuteAuditError(self.retention_error)
        if result.status and not self.fields["body_file"]:
            raise MinuteAuditError("minute audit has no complete response body; do not retry")
        self.save("response_retained" if result.status else "no_http_response")


@contextmanager
def minute_request(code: str) -> Iterator[MinuteRequest]:
    try:
        request = MinuteRequest(_private_directory(), code)
    except OSError:
        raise MinuteAuditError("minute audit unavailable before egress") from None
    request.save("checking")
    try:
        yield request
    except Exception as exc:
        outcome = str(request.fields["outcome"])
        if isinstance(exc, egress.EgressDenied) and request.fields["http_status"] is None:
            request.fields["delivery"] = "not_sent"
        request.save(
            outcome if outcome == "credential_echo_rejected" else "failed",
            exception=type(exc).__name__,
            failed_at_stage=outcome,
            refusal=exc.code if isinstance(exc, egress.EgressDenied) else None,
        )
        raise
