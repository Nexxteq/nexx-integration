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

import hashlib
import re
import secrets
from collections import deque
from typing import Any

CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32 (no I L O U)
CODE_LENGTH = 10
STORE_VERSION = 1
STORE_KEY = "nexx_integration.onboarding"
PRUNE_AFTER = 30 * 86400  # finished invitations are dropped 30 days after expiry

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
        self._trim(now)
        self._failures.append(now)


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
        record = self._data["invitations"][inv_id]
        record["used_at"] = now
        record["used_by"] = user_id
        self._data["accounts"][user_id] = {"email": email}
        await self._save()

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

    def _prune(self, now: float) -> None:
        invitations = self._data["invitations"]
        for inv_id in [i for i, r in invitations.items() if now >= r["expires_at"] + PRUNE_AFTER]:
            del invitations[inv_id]
