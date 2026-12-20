"""core/onboarding.py: codes, field rules, invitation book, failure limiter (card #55).

Loaded by path (no Home Assistant needed). Run:
    cd tests && ../.venv/bin/python -m pytest -q -p no:cacheprovider test_onboarding.py
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"


def _load():
    spec = importlib.util.spec_from_file_location("nexx_onboarding", REPO / "core" / "onboarding.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ob = _load()

DAY = 86400.0
T0 = 1_800_000_000.0


class FakeStore:
    """Same surface as homeassistant.helpers.storage.Store (load/save)."""

    def __init__(self, data=None):
        self.data = data
        self.saves = 0

    async def async_load(self):
        return json.loads(json.dumps(self.data)) if self.data is not None else None

    async def async_save(self, data):
        self.data = json.loads(json.dumps(data))  # must be JSON-safe
        self.saves += 1


async def _book(data=None):
    store = FakeStore(data)
    book = ob.InvitationBook(store)
    await book.async_load()
    return book, store


def _code_of(err):
    return err.value.code


# ---- codes -------------------------------------------------------------------

def test_typed_code_is_10_crockford_chars_and_token_is_long():
    token, code = ob.generate_secrets()
    assert len(code) == 10 and set(code) <= set(ob.CODE_ALPHABET)
    assert len(token) >= 22


def test_secrets_are_random():
    assert len({ob.generate_secrets() for _ in range(50)}) == 50


def test_format_code_groups_in_fives():
    assert ob.format_code("ABCDE12345") == "ABCDE-12345"


@pytest.mark.parametrize("typed", ["abcde-12345", " ABCDE 12345 ", "ABCDE12345"])
def test_normalize_code_case_dash_space(typed):
    assert ob.normalize_code(typed) == "ABCDE12345"


def test_normalize_code_maps_lookalikes():
    assert ob.normalize_code("o0iIlL") == "001111"


# ---- field rules -------------------------------------------------------------

GOOD = {"code": "ABCDE-12345", "name": " Ana ", "email": " Ana@Example.COM ",
        "username": " Ana.Silva ", "password": "correct horse"}


def test_validate_registration_normalizes():
    out = ob.validate_registration(dict(GOOD))
    assert out == {"code": "ABCDE-12345", "name": "Ana", "email": "ana@example.com",
                   "username": "ana.silva", "password": "correct horse"}


@pytest.mark.parametrize("body", [None, [], "x", {}, {**GOOD, "password": 5}, {k: v for k, v in GOOD.items() if k != "email"}])
def test_validate_registration_rejects_bad_shape(body):
    with pytest.raises(ob.OnboardingError) as err:
        ob.validate_registration(body)
    assert _code_of(err) == "invalid_request" and err.value.status == 400


@pytest.mark.parametrize("field,value,code", [
    ("name", "   ", "invalid_name"),
    ("name", "x" * 65, "invalid_name"),
    ("email", "no-at-sign", "invalid_email"),
    ("email", "a@b", "invalid_email"),
    ("email", "a b@c.de", "invalid_email"),
    ("email", "a@" + "b" * 250 + ".de", "invalid_email"),
    ("username", "ab", "invalid_username"),
    ("username", "x" * 33, "invalid_username"),
    ("username", "ana silva", "invalid_username"),
    ("username", "ana@home", "invalid_username"),
    ("password", "short", "weak_password"),
    ("password", "x" * 257, "weak_password"),
])
def test_validate_registration_field_rules(field, value, code):
    with pytest.raises(ob.OnboardingError) as err:
        ob.validate_registration({**GOOD, field: value})
    assert _code_of(err) == code and err.value.status == 400


def test_password_is_not_trimmed():
    assert ob.validate_registration({**GOOD, "password": "  spaced  "})["password"] == "  spaced  "


# ---- invitation book --------------------------------------------------------

async def test_create_then_find_by_token_and_by_typed_code():
    book, store = await _book()
    inv, token, code = await book.async_create(now=T0, valid_days=7, created_by="admin1", note="flat 2")
    assert store.saves == 1
    assert book.find(token, now=T0)["id"] == inv["id"]
    assert book.find(ob.format_code(code).lower(), now=T0)["id"] == inv["id"]
    assert inv["expires_at"] == T0 + 7 * DAY
    assert inv["note"] == "flat 2" and inv["created_by"] == "admin1"


async def test_secrets_are_stored_only_hashed():
    book, store = await _book()
    _, token, code = await book.async_create(now=T0, valid_days=7, created_by="a", note="")
    raw = json.dumps(store.data)
    assert token not in raw and code not in raw
    assert ob.hash_secret(token) in raw


async def test_find_unknown_code():
    book, _ = await _book()
    await book.async_create(now=T0, valid_days=7, created_by="a", note="")
    with pytest.raises(ob.OnboardingError) as err:
        book.find("ZZZZZ-ZZZZZ", now=T0)
    assert _code_of(err) == "invalid_code" and err.value.status == 400


async def test_find_empty_code_is_invalid():
    book, _ = await _book()
    with pytest.raises(ob.OnboardingError) as err:
        book.find("  ", now=T0)
    assert _code_of(err) == "invalid_code"


async def test_find_expired():
    book, _ = await _book()
    _, token, _ = await book.async_create(now=T0, valid_days=1, created_by="a", note="")
    with pytest.raises(ob.OnboardingError) as err:
        book.find(token, now=T0 + DAY + 1)
    assert _code_of(err) == "code_expired" and err.value.status == 410


async def test_mark_used_then_find_says_used_and_email_is_kept():
    book, store = await _book()
    inv, token, _ = await book.async_create(now=T0, valid_days=7, created_by="a", note="")
    await book.async_mark_used(inv["id"], user_id="u1", email="ana@example.com", now=T0 + 5)
    with pytest.raises(ob.OnboardingError) as err:
        book.find(token, now=T0 + 6)
    assert _code_of(err) == "code_used" and err.value.status == 410
    assert book.email_in_use("ana@example.com", existing_user_ids={"u1"})
    reloaded, _ = await _book(store.data)
    assert reloaded.email_in_use("ana@example.com", existing_user_ids={"u1"})


async def test_email_of_a_deleted_user_is_free_again():
    book, _ = await _book()
    inv, _, _ = await book.async_create(now=T0, valid_days=7, created_by="a", note="")
    await book.async_mark_used(inv["id"], user_id="u1", email="ana@example.com", now=T0)
    assert not book.email_in_use("ana@example.com", existing_user_ids={"u2"})
    assert not book.email_in_use("bob@example.com", existing_user_ids={"u1"})


async def test_revoke():
    book, _ = await _book()
    inv, token, _ = await book.async_create(now=T0, valid_days=7, created_by="a", note="")
    assert await book.async_revoke(inv["id"]) is True
    assert await book.async_revoke(inv["id"]) is False
    with pytest.raises(ob.OnboardingError) as err:
        book.find(token, now=T0)
    assert _code_of(err) == "invalid_code"


async def test_list_open_hides_used_expired_and_secrets():
    book, _ = await _book()
    open_inv, _, _ = await book.async_create(now=T0, valid_days=7, created_by="a", note="open")
    used, _, _ = await book.async_create(now=T0, valid_days=7, created_by="a", note="used")
    await book.async_create(now=T0, valid_days=1, created_by="a", note="expired")
    await book.async_mark_used(used["id"], user_id="u1", email="x@y.zz", now=T0)
    listed = book.list_open(now=T0 + 2 * DAY)
    assert [i["invitation_id"] for i in listed] == [open_inv["id"]]
    assert set(listed[0]) == {"invitation_id", "note", "created_at", "expires_at"}


async def test_create_prunes_invitations_finished_long_ago():
    book, store = await _book()
    old, _, _ = await book.async_create(now=T0, valid_days=1, created_by="a", note="")
    await book.async_create(now=T0 + 40 * DAY, valid_days=7, created_by="a", note="")
    assert old["id"] not in store.data["invitations"]


# ---- failure limiter -----------------------------------------------------------

def test_limiter_blocks_after_max_failures_in_window():
    lim = ob.FailureLimiter(max_failures=3, window=600)
    for i in range(3):
        assert not lim.blocked(now=T0 + i)
        lim.record(now=T0 + i)
    assert lim.blocked(now=T0 + 10)
    assert not lim.blocked(now=T0 + 601)  # oldest failure left the window


def test_limiter_defaults_are_10_per_10_minutes():
    lim = ob.FailureLimiter()
    assert (lim.max_failures, lim.window) == (10, 600)
