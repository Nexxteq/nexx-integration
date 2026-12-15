# Identity Resolver Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Voice PE commands identify the user like app chat does (user id, HA token, HA context), with Assist Speaker ID optional.

**Architecture:** One resolver module (`core/identity.py`) returns an `Identity` for an app HTTP request or an HA conversation turn. Voice/HA turns get a 30-minute access token minted from the user's existing Nexxteq app login (`client_id == "https://app.nexxteq.com"`). Downstream (add-on, Nexx API) is unchanged. Spec: `docs/superpowers/specs/2026-12-15-identity-resolver-design.md`.

**Tech Stack:** Python 3.11+, Home Assistant custom integration, pytest (run from `tests/`; HA is not installed, modules are loaded by path with fakes).

**Test command:** `cd tests && ../.venv/bin/python -m pytest -q -p no:cacheprovider --continue-on-collection-errors`. Baseline on `main`: 2 failed, 9 errors (venv Python 3.11 cannot parse `type X = ...` in `core/runtime.py`; unrelated).

---

## File structure

| File | Responsibility |
|---|---|
| `custom_components/nexx_integration/core/identity.py` | `Identity`, `identity_from_request`, `mint_app_token`, `identity_for_conversation` (+ existing `resolve_request_user_id`) |
| `custom_components/nexx_integration/core/speaker.py` | Optional Speaker ID lookup; `extra_prompt` reduced to forwarding HA's `extra_system_prompt` |
| `custom_components/nexx_integration/__init__.py` | Chat view uses `identity_from_request` |
| `custom_components/nexx_integration/conversation.py` | Agent uses `identity_for_conversation` |
| `tests/test_identity_resolver.py` | Resolver tests |
| `tests/test_speaker.py` | Updated for the removed name line |

---

### Task 1: `Identity` + `identity_from_request`

**Files:** Modify `custom_components/nexx_integration/core/identity.py`; Create `tests/test_identity_resolver.py`

- [ ] **Step 1: failing test** — `tests/test_identity_resolver.py`:

```python
"""Identity resolver: app token, HA context user, Speaker ID voice, nobody."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"
APP = "https://app.nexxteq.com"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, REPO / "core" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _request(user=None, token=None, context="ctx"):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    data = {"hass_user": user, "hass_context": context}
    return SimpleNamespace(headers=headers, get=data.get)


def test_request_with_token():
    idm = _load("identity")
    got = idm.identity_from_request(_request(SimpleNamespace(id="u1"), "tok"))
    assert got == idm.Identity("u1", "tok", "ctx", "token")


def test_request_without_user():
    idm = _load("identity")
    got = idm.identity_from_request(_request(None, None, None))
    assert got == idm.Identity("default_user", "", None, "none")
```

- [ ] **Step 2:** run `cd tests && ../.venv/bin/python -m pytest -q -p no:cacheprovider test_identity_resolver.py` → FAIL (`Identity` missing).

- [ ] **Step 3: implement** — append to `core/identity.py` (keep `resolve_request_user_id`):

```python
from dataclasses import dataclass

DEFAULT_USER = "default_user"


@dataclass(frozen=True)
class Identity:
    """Who a request is for, in the shape every downstream path expects."""

    user_id: str
    ha_token: str
    context: Any
    source: str  # "token" | "context" | "voice" | "none"


def identity_from_request(request: Any) -> Identity:
    """App chat: the authenticated HA user and the request's own bearer token."""
    user = request.get("hass_user")
    auth = request.headers.get("Authorization", "")
    token = auth[7:] if auth.startswith("Bearer ") else ""
    return Identity(
        user_id=resolve_request_user_id(user),
        ha_token=token,
        context=request.get("hass_context"),
        source="token" if user else "none",
    )
```

- [ ] **Step 4:** rerun → 2 passed. Also `test_identity.py` still passes.
- [ ] **Step 5:** commit `feat(identity): Identity + identity_from_request`.

### Task 2: `mint_app_token`

**Files:** Modify `core/identity.py`; Test `tests/test_identity_resolver.py`

- [ ] **Step 1: failing tests** (append):

```python
def _rt(client_id=APP, used_minutes_ago=5, expire_at=None, token_type="normal"):
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        client_id=client_id,
        token_type=token_type,
        expire_at=expire_at,
        last_used_at=now - timedelta(minutes=used_minutes_ago),
        created_at=now - timedelta(days=30),
    )


class _Auth:
    def __init__(self, users, fail=False):
        self.users, self.fail, self.minted_from = users, fail, None

    async def async_get_user(self, user_id):
        return self.users.get(user_id)

    def async_create_access_token(self, refresh_token, remote_ip=None):
        if self.fail:
            raise RuntimeError("boom")
        self.minted_from = refresh_token
        return "minted"


def _hass(tokens, active=True, fail=False):
    user = SimpleNamespace(is_active=active, refresh_tokens={str(i): t for i, t in enumerate(tokens)})
    return SimpleNamespace(auth=_Auth({"u1": user}, fail))


def _run(coro):
    return asyncio.run(coro)


def test_mint_uses_most_recent_app_login():
    idm = _load("identity")
    old, new = _rt(used_minutes_ago=60), _rt(used_minutes_ago=1)
    hass = _hass([old, new, _rt(client_id="https://home-assistant.io/iOS", used_minutes_ago=0)])
    assert _run(idm.mint_app_token(hass, "u1")) == "minted"
    assert hass.auth.minted_from is new


def test_mint_ignores_expired_and_other_clients():
    idm = _load("identity")
    hass = _hass([_rt(expire_at=time.time() - 10), _rt(client_id="other")])
    assert _run(idm.mint_app_token(hass, "u1")) == ""


def test_mint_no_user_inactive_or_error():
    idm = _load("identity")
    assert _run(idm.mint_app_token(_hass([_rt()]), "nobody")) == ""
    assert _run(idm.mint_app_token(_hass([_rt()], active=False), "u1")) == ""
    assert _run(idm.mint_app_token(_hass([_rt()], fail=True), "u1")) == ""
```

- [ ] **Step 2:** run → FAIL (`mint_app_token` missing).
- [ ] **Step 3: implement** (add to `core/identity.py`; add `import logging`, `import time`, `_LOGGER = logging.getLogger(__name__)`):

```python
APP_CLIENT_ID = "https://app.nexxteq.com"


def _last_use(token: Any) -> float:
    when = getattr(token, "last_used_at", None) or getattr(token, "created_at", None)
    return when.timestamp() if when else 0.0


async def mint_app_token(hass: Any, user_id: str) -> str:
    """A fresh access token from the user's existing Nexxteq app login, or "".

    Never creates users or logins: no app login (or any error) returns "".
    """
    try:
        user = await hass.auth.async_get_user(user_id)
        if user is None or not user.is_active:
            return ""
        now = time.time()
        logins = [
            t
            for t in user.refresh_tokens.values()
            if t.client_id == APP_CLIENT_ID
            and t.token_type == "normal"
            and not (t.expire_at and t.expire_at < now)
        ]
        if not logins:
            return ""
        newest = max(logins, key=_last_use)
        return hass.auth.async_create_access_token(newest)
    except Exception:  # noqa: BLE001 - identity must never break a turn
        _LOGGER.debug("Could not mint an app token for a user", exc_info=True)
        return ""
```

- [ ] **Step 4:** rerun → all pass.
- [ ] **Step 5:** commit `feat(identity): mint access token from existing app login`.

### Task 3: `identity_for_conversation`

**Files:** Modify `core/identity.py`; Test `tests/test_identity_resolver.py`

- [ ] **Step 1: failing tests** (append):

```python
class _Ctx:
    def __init__(self, user_id=None, parent_id=None, id="c0"):
        self.user_id, self.parent_id, self.id = user_id, parent_id, id


def _input(user_id=None):
    return SimpleNamespace(context=_Ctx(user_id))


def _speaker(user_id):
    return lambda hass: SimpleNamespace(speaker="rui", name="Rui", user_id=user_id)


def _conv(idm, hass, user_input, get_speaker=None):
    _load("speaker")
    return _run(idm.identity_for_conversation(
        hass, user_input, get_speaker=get_speaker or (lambda h: None), make_context=_Ctx))


def test_context_user_wins_over_voice():
    idm = _load("identity")
    got = _conv(idm, _hass([_rt()]), _input("u1"), _speaker("u2"))
    assert (got.user_id, got.ha_token, got.source) == ("u1", "minted", "context")
    assert got.context.user_id == "u1" and got.context.parent_id == "c0"


def test_recognised_voice():
    idm = _load("identity")
    got = _conv(idm, _hass([_rt()]), _input(), _speaker("u1"))
    assert (got.user_id, got.ha_token, got.source) == ("u1", "minted", "voice")
    assert got.context.user_id == "u1"


def test_voice_user_without_app_login_still_identified():
    idm = _load("identity")
    got = _conv(idm, _hass([]), _input(), _speaker("u1"))
    assert (got.user_id, got.ha_token, got.source) == ("u1", "", "voice")


def test_nobody_keeps_original_context():
    idm = _load("identity")
    ui = _input()
    for getter in (lambda h: None, _speaker(None), lambda h: (_ for _ in ()).throw(RuntimeError())):
        got = _conv(idm, _hass([_rt()]), ui, getter)
        assert got == idm.Identity("default_user", "", ui.context, "none")
```

- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3: implement** (add to `core/identity.py`):

```python
def _default_make_context(**kwargs: Any) -> Any:
    from homeassistant.core import Context

    return Context(**kwargs)


async def identity_for_conversation(
    hass: Any,
    user_input: Any,
    *,
    get_speaker: Any = None,
    make_context: Any = None,
) -> Identity:
    """HA conversation turn (Voice PE, HA Assist): HA context user, else voice, else nobody.

    The returned context is for the LLM tool context only; HA's own conversation
    context is never replaced (its chat sessions refuse a user change).
    """
    from .speaker import current_speaker

    original = getattr(user_input, "context", None)
    user_id = getattr(original, "user_id", None)
    source = "context"
    if not user_id:
        speaker = current_speaker(hass, get_speaker)
        user_id = speaker.user_id if speaker else None
        source = "voice"
    if not user_id:
        return Identity(DEFAULT_USER, "", original, "none")
    make = make_context or _default_make_context
    context = make(user_id=user_id, parent_id=getattr(original, "id", None))
    return Identity(user_id, await mint_app_token(hass, user_id), context, source)
```

Note: `from .speaker import` needs the package; for by-path test loading, the test pre-loads `speaker` as a top-level module. Make the import tolerant:

```python
    try:
        from .speaker import current_speaker
    except ImportError:
        from speaker import current_speaker  # tests load modules by path
```

- [ ] **Step 4:** rerun → all pass.
- [ ] **Step 5:** commit `feat(identity): identity_for_conversation (context user, voice, none)`.

### Task 4: drop the automatic speaker name line

**Files:** Modify `core/speaker.py`, `tests/test_speaker.py`

- [ ] **Step 1:** in `tests/test_speaker.py`, replace `test_extra_prompt` with:

```python
def test_extra_prompt_only_forwards_ha_prompt():
    sp = _load()
    assert sp.extra_prompt("Be brief.") == "Be brief."
    assert sp.extra_prompt("  ") == ""
    assert sp.extra_prompt(None) == ""
```

and change `test_conversation_never_switches_ha_context_user` to assert `"identity_for_conversation(" in source` instead of `"current_speaker(self.hass)"`.

- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** in `core/speaker.py` delete `SPEAKER_LINE` and `resolve_user_id`, and replace `extra_prompt` with:

```python
def extra_prompt(extra_system_prompt: str | None) -> str:
    """HA's extra_system_prompt for this turn, forwarded as is ("" for none)."""
    return (extra_system_prompt or "").strip()
```

Update the module docstring: identity is resolved in `core/identity.py`; no name is added to the prompt. Remove `test_context_user_wins_over_speaker` / `resolve_user_id` usages from `tests/test_speaker.py`.

- [ ] **Step 4:** rerun → pass. (conversation test passes after Task 6.)
- [ ] **Step 5:** commit `refactor(speaker): identity moves to resolver; no name line`.

### Task 5: chat view uses the resolver

**Files:** Modify `custom_components/nexx_integration/__init__.py` (chat view, ~lines 619-640 and the LLMContext / addon call)

- [ ] **Step 1:** replace

```python
            user_id = resolve_request_user_id(request.get("hass_user"))

            # Extract HA token from Authorization header for downstream API calls
            ha_token = ""
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                ha_token = auth_header[7:]  # Remove "Bearer " prefix
```

with

```python
            identity = identity_from_request(request)
            user_id, ha_token = identity.user_id, identity.ha_token
```

and `context=request.get("hass_context")` in the chat view's `llm.LLMContext(...)` with `context=identity.context`. Import: `from .core.identity import identity_from_request, resolve_request_user_id`.

- [ ] **Step 2:** `tests/test_identity.py::test_chat_view_ignores_body_user_id` asserts the old call string; update its second assert to `assert "identity_from_request(request)" in source`.
- [ ] **Step 3:** run suite → no new failures.
- [ ] **Step 4:** commit `refactor(chat): resolve identity through identity_from_request`.

### Task 6: conversation agent uses the resolver

**Files:** Modify `custom_components/nexx_integration/conversation.py`

- [ ] **Step 1:** import `from .core.identity import identity_for_conversation` and `from .core.speaker import extra_prompt` (drop `current_speaker`, `resolve_user_id`).
- [ ] **Step 2:** replace the "Determine user" block with:

```python
        # Who is this? HA context user, else the voice speaker (Assist Speaker ID,
        # optional), else nobody. Same three values the app chat path sends.
        identity = await identity_for_conversation(self.hass, user_input)
        user_id = identity.user_id
        _LOGGER.debug(
            "Conversation identity: source=%s token=%s", identity.source, bool(identity.ha_token)
        )
```

- [ ] **Step 3:** in `llm.LLMContext(...)` use `context=identity.context`; replace the `turn_prompt = extra_prompt(getattr(...), speaker)` call with `turn_prompt = extra_prompt(getattr(user_input, "extra_system_prompt", None))`; in `addon_client.conversation(...)` pass `ha_token=identity.ha_token` and delete the stale "ha_token is empty" comment.
- [ ] **Step 4:** `../.venv/bin/python -m py_compile ../custom_components/nexx_integration/conversation.py ../custom_components/nexx_integration/__init__.py` and run suite → new tests pass, same 2 failed / 9 errors baseline.
- [ ] **Step 5:** commit `feat(voice): conversation agent identifies the user like app chat`.

### Task 7: release and live test

- [ ] Bump `manifest.json` to `1.6.6`; commit.
- [ ] Push branch, open PR (attribution footer), merge with `--admin` after `pytest` + `hassfest` pass, tag `v1.6.6`, wait for the Release workflow.
- [ ] HACS: `update_information` then `download` v1.6.6. **Ask the user before restarting HA.**
- [ ] Speaker ID options (entry `01M9T1SQHG7YRTCPS7PTRQNXF6`): prompt `""`, keep agent `conversation.nexx_integration`, `set_user` false, Rui → `person.rui_molefas`.
- [ ] Live (batcave): "Create a scene called Voice Test with the cabinet light on" → scene in Rui's app scenes; "Activate Voice Test" → light on; logbook shows Rui. Check Nexx add-on log for the scene call (no 401).
