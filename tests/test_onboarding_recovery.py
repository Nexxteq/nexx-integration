"""Forgot password (card #55, chunk 4): recover / reset, HA auth and email faked."""
from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1] / "custom_components" / "nexx_integration"


def _load():
    spec = importlib.util.spec_from_file_location("nexx_onboarding_rec", REPO / "core" / "onboarding.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ob = _load()


class FakeStore:
    def __init__(self, data=None):
        self.data = data

    async def async_load(self):
        return json.loads(json.dumps(self.data)) if self.data is not None else None

    async def async_save(self, data):
        self.data = json.loads(json.dumps(data))


class FakeAuth:
    def __init__(self):
        self.users = {"u1": "ana", "u2": "rui"}  # user_id -> username
        self.passwords = {}
        self.revoked = []

    async def existing_user_ids(self):
        return set(self.users)

    async def set_password(self, user_id, password):
        if user_id not in self.users:
            raise ob.OnboardingError("invalid_code", "x")
        self.passwords[user_id] = password
        return self.users[user_id]

    async def revoke_sessions(self, user_id):
        self.revoked.append(user_id)


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def env():
    store = FakeStore({"invitations": {}, "accounts": {"u1": {"email": "ana@example.com"},
                                                        "gone": {"email": "old@example.com"}}})
    book = ob.InvitationBook(store)
    run(book.async_load())
    sent = []

    async def send(email, code, language):
        sent.append((email, code, language))

    clock = Clock()
    auth = FakeAuth()
    limiter = ob.FailureLimiter()
    rec = ob.Recovery(book, auth, send, limiter=limiter, clock=clock)
    return rec, sent, auth, clock, limiter


def err(coro):
    with pytest.raises(ob.OnboardingError) as e:
        run(coro)
    return e.value


def test_recover_known_email_sends_a_6_digit_code(env):
    rec, sent, *_ = env
    assert run(rec.recover({"email": " Ana@Example.com ", "language": "pt"})) == {"sent": True}
    assert len(sent) == 1
    email, code, lang = sent[0]
    assert email == "ana@example.com" and lang == "pt"
    assert len(code) == 6 and code.isdigit()


def test_recover_unknown_or_deleted_user_looks_the_same(env):
    rec, sent, *_ = env
    assert run(rec.recover({"email": "nobody@example.com"})) == {"sent": True}
    assert run(rec.recover({"email": "old@example.com"})) == {"sent": True}  # user no longer exists
    assert sent == []


def test_recover_bad_body(env):
    rec, *_ = env
    assert err(rec.recover({"email": "nope"})).code == "invalid_email"
    assert err(rec.recover({})).code == "invalid_request"
    assert err(rec.recover("x")).code == "invalid_request"


def test_recover_language_defaults_to_en(env):
    rec, sent, *_ = env
    run(rec.recover({"email": "ana@example.com", "language": "de"}))
    assert sent[0][2] == "en"


def test_send_failure_is_not_told_to_the_caller(env):
    rec, *_ = env

    async def broken(*a):
        raise RuntimeError("relay down")

    rec._send = broken
    assert run(rec.recover({"email": "ana@example.com"})) == {"sent": True}


def test_at_most_3_sends_per_hour_per_account(env):
    rec, sent, _, clock, _ = env
    for _ in range(5):
        assert run(rec.recover({"email": "ana@example.com"})) == {"sent": True}
        clock.t += 60
    assert len(sent) == 3
    clock.t += 3600
    run(rec.recover({"email": "ana@example.com"}))
    assert len(sent) == 4


def test_recover_global_rate_limit(env):
    rec, *_ = env
    for _ in range(20):
        run(rec.recover({"email": "nobody@example.com"}))
    assert err(rec.recover({"email": "nobody@example.com"})).status == 429


def _code(rec, sent):
    run(rec.recover({"email": "ana@example.com"}))
    return sent[-1][1]


def test_reset_with_the_code_sets_password_and_signs_out_everywhere(env):
    rec, sent, auth, *_ = env
    code = _code(rec, sent)
    out = run(rec.reset({"email": "ana@example.com", "code": code, "password": "new pass 12"}))
    assert out == {"username": "ana"}
    assert auth.passwords == {"u1": "new pass 12"}
    assert auth.revoked == ["u1"]
    # single use
    assert err(rec.reset({"email": "ana@example.com", "code": code, "password": "again pass"})).code == "invalid_code"


def test_new_code_replaces_the_old_one(env):
    rec, sent, auth, clock, _ = env
    first = _code(rec, sent)
    clock.t += 1
    second = _code(rec, sent)
    if first != second:
        assert err(rec.reset({"email": "ana@example.com", "code": first, "password": "new pass 12"})).code == "invalid_code"
    assert run(rec.reset({"email": "ana@example.com", "code": second, "password": "new pass 12"}))["username"] == "ana"


def test_reset_expired(env):
    rec, sent, auth, clock, _ = env
    code = _code(rec, sent)
    clock.t += 15 * 60
    e = err(rec.reset({"email": "ana@example.com", "code": code, "password": "new pass 12"}))
    # same as an unknown email: an expiry must not reveal that the account exists
    assert (e.code, e.status) == ("invalid_code", 400)
    assert auth.passwords == {}


def test_five_wrong_tries_void_the_code(env):
    rec, sent, auth, _, limiter = env
    code = _code(rec, sent)
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        assert err(rec.reset({"email": "ana@example.com", "code": wrong, "password": "new pass 12"})).code == "invalid_code"
    assert err(rec.reset({"email": "ana@example.com", "code": code, "password": "new pass 12"})).code == "invalid_code"
    assert auth.passwords == {}


def test_wrong_codes_count_for_the_shared_limiter(env):
    rec, sent, auth, clock, limiter = env
    for _ in range(10):
        err(rec.reset({"email": "nobody@example.com", "code": "123456", "password": "new pass 12"}))
    e = err(rec.reset({"email": "ana@example.com", "code": "123456", "password": "new pass 12"}))
    assert (e.code, e.status) == ("rate_limited", 429)
    assert limiter.blocked(clock())


def test_reset_field_rules(env):
    rec, sent, *_ = env
    code = _code(rec, sent)
    assert err(rec.reset({"email": "ana@example.com", "code": code, "password": "short"})).code == "weak_password"
    assert err(rec.reset({"email": "x", "code": code, "password": "new pass 12"})).code == "invalid_email"
    assert err(rec.reset({"email": "ana@example.com", "code": "12ab56", "password": "new pass 12"})).code == "invalid_code"
    assert err(rec.reset({"email": "ana@example.com"})).code == "invalid_request"
    # field errors do not use up the code
    assert run(rec.reset({"email": "ana@example.com", "code": code, "password": "new pass 12"}))["username"] == "ana"


def test_code_never_kept_in_clear(env):
    rec, sent, *_ = env
    code = _code(rec, sent)
    assert code not in repr(rec._codes)


def test_user_for_email(env):
    rec, *_ = env
    book = rec._book
    assert book.user_for_email("ana@example.com", existing_user_ids={"u1"}) == "u1"
    assert book.user_for_email("old@example.com", existing_user_ids={"u1"}) is None
    assert book.user_for_email("x@example.com", existing_user_ids={"u1"}) is None


def test_revoke_failure_still_reports_the_new_password(env):
    rec, sent, auth, *_ = env

    async def boom(user_id):
        raise RuntimeError("token store")

    auth.revoke_sessions = boom
    code = _code(rec, sent)
    assert run(rec.reset({"email": "ana@example.com", "code": code, "password": "new pass 12"})) == {
        "username": "ana"
    }
    assert auth.passwords == {"u1": "new pass 12"}
