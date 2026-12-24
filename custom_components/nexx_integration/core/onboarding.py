"""Customer onboarding: invitation codes, field rules, failure limiter (card #55).

Pure logic, no Home Assistant imports: tests load this file on its own. The HA
side (creating the user, the views, the admin actions) is in
``onboarding_ha.py`` / ``onboarding_views.py`` / ``../onboarding_actions.py``.

An invitation has two secrets, both stored only as SHA-256:
- ``token``: 128-bit urlsafe string, carried in the join link / QR;
- ``code``: 10 Crockford base32 characters (50 bit) for typing, shown XXXXX-XXXXX.
Both are random and single-use, so a plain hash is enough (no salt/KDF), and
unknown codes are counted by ``FailureLimiter`` to stop guessing.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import hmac
import logging
import re
import secrets
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Callable, Protocol
from urllib.parse import urlencode

_LOGGER = logging.getLogger(__name__)

CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32 (no I L O U)
CODE_LENGTH = 10
STORE_VERSION = 1
STORE_KEY = "nexx_integration.onboarding"
PRUNE_AFTER = 30 * 86400  # finished invitations are dropped 30 days after expiry
JOIN_URL = "https://app.nexxteq.com/join"

_LOOKALIKES = str.maketrans({"O": "0", "I": "1", "L": "1"})
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,32}$")
_FIELDS = ("code", "name", "email", "username", "password")


class OnboardingError(Exception):
    """A request the app should show as a clear error (``code`` is stable)."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.message = message


# ---- codes -----------------------------------------------------------------

def generate_secrets() -> tuple[str, str]:
    """Return (link token, typed code)."""
    token = secrets.token_urlsafe(16)
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    return token, code


def format_code(code: str) -> str:
    return f"{code[:5]}-{code[5:]}"


def normalize_code(typed: str) -> str:
    """Uppercase, drop dashes/spaces, map O->0 and I/L->1."""
    return re.sub(r"[\s-]", "", typed).upper().translate(_LOOKALIKES)


def hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def build_join_link(ha_url: str, token: str) -> str | None:
    """Link/QR the app opens: carries this home's HA URL + the link token (D1 = A).

    In the #fragment, not the ?query: browsers never send a fragment to the
    server, so the token stays out of the web server's and Cloudflare's logs.
    None when the home is not https: the app refuses such links (the password
    is sent there next); the typed code still works.
    """
    if not ha_url.lower().startswith("https://"):
        return None
    return f"{JOIN_URL}#{urlencode({'h': ha_url.rstrip('/'), 'c': token})}"


# ---- field rules -----------------------------------------------------------

def validate_registration(body: Any) -> dict[str, str]:
    """Check and normalise a register body. Raises OnboardingError."""
    if not isinstance(body, dict) or not all(isinstance(body.get(f), str) for f in _FIELDS):
        raise OnboardingError("invalid_request", "Expected code, name, email, username and password.")
    name = body["name"].strip()
    if not 1 <= len(name) <= 64:
        raise OnboardingError("invalid_name", "Name must be 1 to 64 characters.")
    email = body["email"].strip().lower()
    if len(email) > 254 or not _EMAIL_RE.match(email):
        raise OnboardingError("invalid_email", "Enter a valid email address.")
    username = body["username"].strip().lower()
    if not _USERNAME_RE.match(username):
        raise OnboardingError(
            "invalid_username",
            "Username must be 3 to 32 characters: letters, digits, dot, dash or underscore.",
        )
    password = body["password"]
    if not 8 <= len(password) <= 256:
        raise OnboardingError("weak_password", "Password must be at least 8 characters.")
    return {"code": body["code"], "name": name, "email": email,
            "username": username, "password": password}


# ---- failure limiter -------------------------------------------------------

class FailureLimiter:
    """Global sliding window of failed code checks (all callers together).

    Global on purpose: behind a tunnel or proxy HA often sees one IP for
    everyone, so a per-IP limit would not hold. Real registrations are rare.
    """

    def __init__(self, max_failures: int = 10, window: float = 600) -> None:
        self.max_failures = max_failures
        self.window = window
        self._failures: deque[float] = deque()

    def _trim(self, now: float) -> None:
        while self._failures and self._failures[0] <= now - self.window:
            self._failures.popleft()

    def blocked(self, now: float) -> bool:
        self._trim(now)
        return len(self._failures) >= self.max_failures

    def record(self, now: float) -> None:
        was_blocked = self.blocked(now)
        self._failures.append(now)
        if not was_blocked and self.blocked(now):
            # Once per trip, so the installer can tell a block from a bug.
            _LOGGER.warning(
                "Customer onboarding paused for %d minutes: too many failed attempts",
                int(self.window // 60),
            )


# ---- invitation book -------------------------------------------------------

class InvitationBook:
    """Invitations + the email of each registered user, in one HA Store.

    Store data: {"invitations": {id: record}, "accounts": {user_id: {"email"}}}.
    """

    def __init__(self, store: Any) -> None:
        self._store = store
        self._data: dict[str, Any] = {"invitations": {}, "accounts": {}}

    async def async_load(self) -> None:
        data = await self._store.async_load()
        if data:
            self._data = {"invitations": data.get("invitations", {}),
                          "accounts": data.get("accounts", {})}

    async def _save(self) -> None:
        await self._store.async_save(self._data)

    async def async_create(
        self, *, now: float, valid_days: int, created_by: str | None, note: str
    ) -> tuple[dict[str, Any], str, str]:
        """New invitation. Returns (record, token, typed code); secrets are not kept."""
        self._prune(now)
        token, code = generate_secrets()
        inv_id = secrets.token_hex(6)
        record = {
            "id": inv_id,
            "token_hash": hash_secret(token),
            "code_hash": hash_secret(code),
            "created_at": now,
            "expires_at": now + valid_days * 86400,
            "created_by": created_by,
            "note": note,
            "used_at": None,
            "used_by": None,
        }
        self._data["invitations"][inv_id] = record
        await self._save()
        return dict(record), token, code

    def find(self, secret: str, *, now: float) -> dict[str, Any]:
        """The usable invitation for a link token or typed code. Raises OnboardingError."""
        raw = secret.strip()
        typed = normalize_code(raw)
        if not raw:
            raise OnboardingError("invalid_code", "This invitation code is not valid.")
        by_token, by_code = hash_secret(raw), hash_secret(typed)
        for record in self._data["invitations"].values():
            if record["token_hash"] == by_token or record["code_hash"] == by_code:
                if record["used_at"] is not None:
                    raise OnboardingError("code_used", "This invitation was already used.", 410)
                if now >= record["expires_at"]:
                    raise OnboardingError("code_expired", "This invitation has expired.", 410)
                return dict(record)
        raise OnboardingError("invalid_code", "This invitation code is not valid.")

    async def async_mark_used(self, inv_id: str, *, user_id: str, email: str, now: float) -> None:
        # Save a copy first: if the save fails, memory still has the code unused.
        data = copy.deepcopy(self._data)
        data["invitations"][inv_id].update(used_at=now, used_by=user_id)
        data["accounts"][user_id] = {"email": email}
        await self._store.async_save(data)
        self._data = data

    async def async_revoke(self, inv_id: str) -> bool:
        if self._data["invitations"].pop(inv_id, None) is None:
            return False
        await self._save()
        return True

    def list_open(self, *, now: float) -> list[dict[str, Any]]:
        return [
            {"invitation_id": r["id"], "note": r["note"],
             "created_at": r["created_at"], "expires_at": r["expires_at"]}
            for r in self._data["invitations"].values()
            if r["used_at"] is None and now < r["expires_at"]
        ]

    def email_in_use(self, email: str, *, existing_user_ids: set[str]) -> bool:
        """True if a user that still exists registered with this email."""
        return any(
            user_id in existing_user_ids and account.get("email") == email
            for user_id, account in self._data["accounts"].items()
        )

    def user_for_email(self, email: str, *, existing_user_ids: set[str]) -> str | None:
        """The user id that registered with this email, if that user still exists."""
        for user_id, account in self._data["accounts"].items():
            if user_id in existing_user_ids and account.get("email") == email:
                return user_id
        return None

    def _prune(self, now: float) -> None:
        invitations = self._data["invitations"]
        for inv_id in [i for i, r in invitations.items() if now >= r["expires_at"] + PRUNE_AFTER]:
            del invitations[inv_id]


# ---- onboarding service ----------------------------------------------------

class AuthOps(Protocol):
    """What onboarding needs from HA auth (real one: onboarding_ha.HaAuthOps)."""

    async def existing_user_ids(self) -> set[str]: ...
    async def create_user(self, *, name: str, username: str, password: str) -> str: ...
    async def remove_user(self, user_id: str, username: str) -> None: ...
    async def add_person(self, name: str, user_id: str) -> None: ...


class Onboarding:
    """check / register, as the unauthenticated views call them."""

    def __init__(
        self,
        book: InvitationBook,
        auth: AuthOps,
        limiter: FailureLimiter | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.book = book
        self._auth = auth
        self._limiter = limiter or FailureLimiter()
        self._clock = clock
        self._lock = asyncio.Lock()

    def _find(self, code: str) -> dict[str, Any]:
        now = self._clock()
        if self._limiter.blocked(now):
            raise OnboardingError("rate_limited", "Too many attempts. Try again in a few minutes.", 429)
        try:
            return self.book.find(code, now=now)
        except OnboardingError as err:
            if err.code == "invalid_code":
                self._limiter.record(now)
            raise

    # -- admin actions (HA admin only; see onboarding_actions.py) --

    async def create_invitation(
        self, *, valid_days: int, note: str, created_by: str | None, ha_url: str
    ) -> dict[str, Any]:
        record, token, code = await self.book.async_create(
            now=self._clock(), valid_days=valid_days, created_by=created_by, note=note
        )
        return {
            "invitation_id": record["id"],
            "code": format_code(code),
            "link": build_join_link(ha_url, token),
            "expires_at": iso(record["expires_at"]),
        }

    def list_invitations(self) -> dict[str, Any]:
        return {"invitations": [
            {**inv, "created_at": iso(inv["created_at"]), "expires_at": iso(inv["expires_at"])}
            for inv in self.book.list_open(now=self._clock())
        ]}

    async def revoke_invitation(self, invitation_id: str) -> bool:
        return await self.book.async_revoke(invitation_id)

    # -- app endpoints (unauthenticated) --

    async def check(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict) or not isinstance(body.get("code"), str):
            raise OnboardingError("invalid_request", "Expected a code.")
        record = self._find(body["code"])
        return {"valid": True, "expires_at": iso(record["expires_at"])}

    async def register(self, body: Any) -> dict[str, Any]:
        fields = validate_registration(body)
        async with self._lock:  # one registration at a time: a code is used once
            record = self._find(fields["code"])
            existing = await self._auth.existing_user_ids()
            if self.book.email_in_use(fields["email"], existing_user_ids=existing):
                raise OnboardingError("email_taken", "This email is already registered.", 409)
            try:
                user_id = await self._auth.create_user(
                    name=fields["name"], username=fields["username"], password=fields["password"]
                )
            except OnboardingError as err:
                if err.code == "username_taken":  # stops probing usernames with one valid code
                    self._limiter.record(self._clock())
                raise
            try:
                await self.book.async_mark_used(
                    record["id"], user_id=user_id, email=fields["email"], now=self._clock()
                )
            except BaseException:
                await self._auth.remove_user(user_id, fields["username"])
                raise
        try:
            await self._auth.add_person(fields["name"], user_id)
        except Exception:  # the account works without a person; HA shows it in Settings
            _LOGGER.warning("Onboarding: could not create the person for a new user", exc_info=True)
        return {"username": fields["username"]}


# ---- forgot password -------------------------------------------------------

RECOVERY_CODE_TTL = 15 * 60
RECOVERY_MAX_TRIES = 5
RECOVERY_SENDS_PER_HOUR = 3
RECOVER_MAX_REQUESTS = 20  # all callers together, per RECOVER_WINDOW
RECOVER_WINDOW = 600
_RECOVERY_CODE_RE = re.compile(r"^\d{6}$")
_LANGUAGES = ("en", "pt")


def _email_field(body: Any) -> str:
    email = body["email"].strip().lower()
    if len(email) > 254 or not _EMAIL_RE.match(email):
        raise OnboardingError("invalid_email", "Enter a valid email address.")
    return email


class RecoveryAuthOps(Protocol):
    """What recovery needs from HA auth (real one: onboarding_ha.HaAuthOps)."""

    async def existing_user_ids(self) -> set[str]: ...
    async def set_password(self, user_id: str, password: str) -> str: ...
    async def revoke_sessions(self, user_id: str) -> None: ...


class Recovery:
    """recover / reset: a 6-digit code by email, then a new password.

    Only accounts made through onboarding have an email, so only they can
    recover. Codes live in memory (a restart voids them) as SHA-256 only.
    ``recover`` answers the same whether or not the email is known; the HA
    side sends the email in the background so timing does not tell either.
    ``reset`` answers ``invalid_code`` for unknown, wrong and expired codes alike.
    """

    def __init__(
        self,
        book: InvitationBook,
        auth: RecoveryAuthOps,
        send_code: Callable[[str, str, str], Any],
        limiter: FailureLimiter | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._book = book
        self._auth = auth
        self._send = send_code
        self._limiter = limiter or FailureLimiter()
        self._clock = clock
        self._lock = asyncio.Lock()
        self._codes: dict[str, dict[str, Any]] = {}  # user_id -> {hash, expires, tries}
        self._sends: dict[str, deque[float]] = {}  # user_id -> send times (last hour)
        self._requests: deque[float] = deque()

    async def recover(self, body: Any) -> dict[str, bool]:
        if not isinstance(body, dict) or not isinstance(body.get("email"), str):
            raise OnboardingError("invalid_request", "Expected an email.")
        email = _email_field(body)
        language = body.get("language") if body.get("language") in _LANGUAGES else "en"
        now = self._clock()
        while self._requests and self._requests[0] <= now - RECOVER_WINDOW:
            self._requests.popleft()
        if len(self._requests) >= RECOVER_MAX_REQUESTS:
            raise OnboardingError("rate_limited", "Too many attempts. Try again in a few minutes.", 429)
        self._requests.append(now)

        async with self._lock:
            user_id = self._book.user_for_email(email, existing_user_ids=await self._auth.existing_user_ids())
            if user_id is None:
                return {"sent": True}
            sends = self._sends.setdefault(user_id, deque())
            while sends and sends[0] <= now - 3600:
                sends.popleft()
            if len(sends) >= RECOVERY_SENDS_PER_HOUR:
                return {"sent": True}
            sends.append(now)
            code = f"{secrets.randbelow(10**6):06d}"
            self._codes[user_id] = {"hash": hash_secret(code), "expires": now + RECOVERY_CODE_TTL, "tries": 0}
        try:
            await self._send(email, code, language)
        except Exception:  # the caller must not learn whether the email exists
            _LOGGER.warning("Password recovery: could not send the code email", exc_info=True)
        return {"sent": True}

    async def reset(self, body: Any) -> dict[str, str]:
        if not isinstance(body, dict) or not all(
            isinstance(body.get(f), str) for f in ("email", "code", "password")
        ):
            raise OnboardingError("invalid_request", "Expected email, code and password.")
        email = _email_field(body)
        code = body["code"].strip()
        password = body["password"]
        if not 8 <= len(password) <= 256:
            raise OnboardingError("weak_password", "Password must be at least 8 characters.")
        now = self._clock()
        if self._limiter.blocked(now):
            raise OnboardingError("rate_limited", "Too many attempts. Try again in a few minutes.", 429)

        async with self._lock:
            user_id = self._book.user_for_email(email, existing_user_ids=await self._auth.existing_user_ids())
            entry = self._codes.get(user_id) if user_id else None
            if entry is not None and now >= entry["expires"]:
                del self._codes[user_id]
                entry = None  # same answer as an unknown email: no account hint
            if (
                entry is None
                or not _RECOVERY_CODE_RE.match(code)
                or not hmac.compare_digest(entry["hash"], hash_secret(code))
            ):
                if entry is not None:
                    entry["tries"] += 1
                    if entry["tries"] >= RECOVERY_MAX_TRIES:
                        del self._codes[user_id]
                self._limiter.record(now)
                raise OnboardingError("invalid_code", "This code is not valid.")
            del self._codes[user_id]  # single use, also if what follows fails
            username = await self._auth.set_password(user_id, password)
            try:
                await self._auth.revoke_sessions(user_id)
            except Exception:  # the password did change: say so, and log loudly
                _LOGGER.exception("Password recovery: new password set, but old sessions were not signed out")
        return {"username": username}
