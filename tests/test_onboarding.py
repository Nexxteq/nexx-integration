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


# ---- helpers for the actions ---------------------------------------------------

def test_iso_is_utc():
    assert ob.iso(0) == "1970-01-01T00:00:00+00:00"


def test_join_link_encodes_ha_url_and_token():
    link = ob.build_join_link("https://home.example.com:8123/", "tok-_en")
    assert link == "https://app.nexxteq.com/join#h=https%3A%2F%2Fhome.example.com%3A8123&c=tok-_en"


def test_join_link_only_for_https_homes():
    # The app refuses links to a plain-http home (the password goes there next),
    # so no link is made: the typed code still works.
    assert ob.build_join_link("http://192.168.1.5:8123", "tok") is None
    assert ob.build_join_link("HTTPS://Home.example.com", "tok") is not None


# ---- Onboarding service (auth ops faked) --------------------------------------

class FakeAuth:
    """Stands in for HaAuthOps (real HA version is tested in test_onboarding_real_ha.py)."""

    def __init__(self, fail_on=None):
        self.users = {}  # user_id -> (name, username, password)
        self.persons = []
        self.removed = []
        self.fail_on = fail_on

    async def existing_user_ids(self):
        return set(self.users)

    async def create_user(self, *, name, username, password):
        if any(u[1] == username for u in self.users.values()):
            raise ob.OnboardingError("username_taken", "taken", 409)
        if self.fail_on == "create":
            raise RuntimeError("boom")
        user_id = f"u{len(self.users) + 1}"
        self.users[user_id] = (name, username, password)
        return user_id

    async def remove_user(self, user_id, username):
        self.removed.append((user_id, username))
        self.users.pop(user_id, None)

    async def add_person(self, name, user_id):
        if self.fail_on == "person":
            raise RuntimeError("no person")
        self.persons.append((name, user_id))


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


async def _service(auth=None, limiter=None, store=None):
    book, store = await _book(store)
    clock = Clock()
    svc = ob.Onboarding(book, auth or FakeAuth(), limiter or ob.FailureLimiter(), clock=clock)
    return svc, book, store, clock


async def _invite(svc, book, **kw):
    _, token, code = await book.async_create(now=T0, valid_days=kw.get("days", 7), created_by="a", note="")
    return token, code


async def _raises(coro):
    with pytest.raises(ob.OnboardingError) as err:
        await coro
    return err.value


async def test_check_valid_code():
    svc, book, _, _ = await _service()
    _, code = await _invite(svc, book)
    assert await svc.check({"code": ob.format_code(code)}) == {
        "valid": True, "expires_at": ob.iso(T0 + 7 * DAY)}


async def test_check_bad_body():
    svc, _, _, _ = await _service()
    assert (await _raises(svc.check({"code": 3}))).code == "invalid_request"
    assert (await _raises(svc.check("x"))).code == "invalid_request"


async def test_register_creates_user_person_and_uses_invite():
    auth = FakeAuth()
    svc, book, store, _ = await _service(auth)
    token, _ = await _invite(svc, book)
    result = await svc.register({**GOOD, "code": token})
    assert result == {"username": "ana.silva"}
    assert auth.users == {"u1": ("Ana", "ana.silva", "correct horse")}
    assert auth.persons == [("Ana", "u1")]
    assert (await _raises(svc.check({"code": token}))).code == "code_used"
    assert store.data["accounts"] == {"u1": {"email": "ana@example.com"}}


async def test_register_rejects_bad_field_before_touching_the_code():
    auth = FakeAuth()
    svc, book, _, _ = await _service(auth)
    token, _ = await _invite(svc, book)
    assert (await _raises(svc.register({**GOOD, "code": token, "password": "x"}))).code == "weak_password"
    assert auth.users == {}
    await svc.check({"code": token})  # still usable


async def test_register_username_taken_keeps_invite():
    auth = FakeAuth()
    auth.users["u9"] = ("Old", "ana.silva", "pw")
    svc, book, _, _ = await _service(auth)
    token, _ = await _invite(svc, book)
    err = await _raises(svc.register({**GOOD, "code": token}))
    assert (err.code, err.status) == ("username_taken", 409)
    await svc.check({"code": token})


async def test_register_email_taken():
    auth = FakeAuth()
    svc, book, _, _ = await _service(auth)
    t1, _ = await _invite(svc, book)
    t2, _ = await _invite(svc, book)
    await svc.register({**GOOD, "code": t1})
    err = await _raises(svc.register({**GOOD, "code": t2, "username": "other", "email": "ANA@example.com"}))
    assert (err.code, err.status) == ("email_taken", 409)


async def test_register_rolls_back_when_saving_the_invite_fails():
    auth = FakeAuth()
    svc, book, store, _ = await _service(auth)
    token, _ = await _invite(svc, book)

    async def broken_save(data):
        raise OSError("disk full")

    store.async_save = broken_save
    with pytest.raises(OSError):
        await svc.register({**GOOD, "code": token})
    assert auth.removed == [("u1", "ana.silva")] and auth.users == {}
    assert book.find(token, now=T0)  # the invite is still usable for a retry
    assert not book.email_in_use("ana@example.com", existing_user_ids={"u1"})


async def test_register_create_failure_propagates_without_using_invite():
    auth = FakeAuth(fail_on="create")
    svc, book, _, _ = await _service(auth)
    token, _ = await _invite(svc, book)
    with pytest.raises(RuntimeError):
        await svc.register({**GOOD, "code": token})
    await svc.check({"code": token})


async def test_register_succeeds_even_if_person_fails():
    auth = FakeAuth(fail_on="person")
    svc, book, _, _ = await _service(auth)
    token, _ = await _invite(svc, book)
    assert await svc.register({**GOOD, "code": token}) == {"username": "ana.silva"}


async def test_unknown_codes_trip_the_limiter_for_everyone():
    svc, book, _, clock = await _service(limiter=ob.FailureLimiter(max_failures=2, window=600))
    token, _ = await _invite(svc, book)
    for _ in range(2):
        assert (await _raises(svc.check({"code": "WRONG-WRONG"}))).code == "invalid_code"
    err = await _raises(svc.check({"code": token}))
    assert (err.code, err.status) == ("rate_limited", 429)
    assert (await _raises(svc.register({**GOOD, "code": token}))).code == "rate_limited"
    clock.t += 601
    await svc.check({"code": token})


async def test_expired_and_used_codes_do_not_count_as_failures():
    svc, book, _, clock = await _service(limiter=ob.FailureLimiter(max_failures=1, window=600))
    token, _ = await _invite(svc, book, days=1)
    clock.t += 2 * DAY
    for _ in range(3):
        assert (await _raises(svc.check({"code": token}))).code == "code_expired"


# ---- admin actions -----------------------------------------------------------------

async def test_create_invitation_returns_code_link_and_expiry():
    svc, book, _, _ = await _service()
    out = await svc.create_invitation(valid_days=3, note="flat 2", created_by="admin1",
                                      ha_url="https://home.example.com")
    assert set(out) == {"invitation_id", "code", "link", "expires_at"}
    assert out["expires_at"] == ob.iso(T0 + 3 * DAY)
    assert len(out["code"]) == 11 and out["code"][5] == "-"
    assert out["link"].startswith("https://app.nexxteq.com/join#h=https%3A%2F%2Fhome.example.com&c=")
    token = out["link"].rsplit("c=", 1)[1]
    assert (await svc.check({"code": token}))["valid"]
    assert (await svc.check({"code": out["code"]}))["valid"]


async def test_list_and_revoke_invitation():
    svc, _, _, _ = await _service()
    out = await svc.create_invitation(valid_days=7, note="n", created_by=None, ha_url="https://h.example")
    listed = svc.list_invitations()
    assert listed == {"invitations": [{"invitation_id": out["invitation_id"], "note": "n",
                                       "created_at": ob.iso(T0), "expires_at": ob.iso(T0 + 7 * DAY)}]}
    assert await svc.revoke_invitation(out["invitation_id"]) is True
    assert svc.list_invitations() == {"invitations": []}
    assert (await _raises(svc.check({"code": out["code"]}))).code == "invalid_code"


async def test_two_registrations_with_one_code_only_one_wins():
    import asyncio
    auth = FakeAuth()
    svc, book, _, _ = await _service(auth)
    token, _ = await _invite(svc, book)
    results = await asyncio.gather(
        svc.register({**GOOD, "code": token}),
        svc.register({**GOOD, "code": token, "username": "bob", "email": "bob@example.com"}),
        return_exceptions=True,
    )
    assert sum(isinstance(r, dict) for r in results) == 1
    assert [r.code for r in results if isinstance(r, ob.OnboardingError)] == ["code_used"]
    assert len(auth.users) == 1


async def test_username_taken_counts_for_the_limiter():
    auth = FakeAuth()
    auth.users["u9"] = ("Old", "ana.silva", "pw")
    svc, book, _, _ = await _service(auth, limiter=ob.FailureLimiter(max_failures=2, window=600))
    token, _ = await _invite(svc, book)
    for _ in range(2):
        assert (await _raises(svc.register({**GOOD, "code": token}))).code == "username_taken"
    assert (await _raises(svc.register({**GOOD, "code": token, "username": "free"}))).code == "rate_limited"


def test_limiter_logs_once_when_it_trips(caplog):
    lim = ob.FailureLimiter(max_failures=2, window=600)
    with caplog.at_level("WARNING"):
        for i in range(4):
            lim.record(now=T0 + i)
    assert len([r for r in caplog.records if "onboarding" in r.getMessage().lower()]) == 1
