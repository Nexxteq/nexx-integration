"""The add-on must get the user's language: its Jev router asks HA's intent
engine in that language ("liga a luz" only matches HA's pt sentences).

Loads core/addon_client.py by path (the repo's flat layout + HA-dependent
core/__init__.py break normal imports in this venv). Runnable directly:

    ./.venv/bin/python tests/test_addon_language.py
"""

from __future__ import annotations

import asyncio
import importlib.util
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"


def _load():
    spec = importlib.util.spec_from_file_location("addon_client", REPO / "core" / "addon_client.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Response:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def raise_for_status(self):
        pass

    async def json(self):
        return {"response": "ok"}


class _Session:
    """Stands in for aiohttp.ClientSession; keeps every JSON body posted."""

    def __init__(self):
        self.payloads: list[dict] = []

    def post(self, url, json):
        self.payloads.append(json)
        return _Response()


def _payload_sent(**kwargs) -> dict:
    client = _load().AddonClient("http://addon:5001")
    session = _Session()

    async def _get_session():
        return session

    client._get_session = _get_session
    asyncio.run(client.conversation(text="liga a luz", conversation_id="c", user_id="u", **kwargs))
    return session.payloads[0]


def _addon_call(source_file: str) -> str:
    """Argument list of the addon_client.conversation(...) call in a file."""
    source = (REPO / source_file).read_text()
    start = source.index("addon_client.conversation(") + len("addon_client.conversation(")
    depth = 1
    for end in range(start, len(source)):
        depth += {"(": 1, ")": -1}.get(source[end], 0)
        if depth == 0:
            return source[start:end]
    raise AssertionError(f"unclosed addon_client.conversation( in {source_file}")


def test_language_is_sent_to_the_addon():
    assert _payload_sent(language="pt")["language"] == "pt"


def test_no_language_is_left_out():
    # The add-on's field is a str: a null would be rejected, a missing one
    # falls back to "en".
    assert "language" not in _payload_sent()


def test_a_language_that_is_not_text_is_left_out():
    # The add-on would answer 422 and the whole chat would fail.
    assert "language" not in _payload_sent(language=1)
    assert "language" not in _payload_sent(language={"code": "pt"})


def test_body_language_is_the_app_language_only_when_it_is_text():
    body_language = _load().body_language
    assert body_language({"language": "pt"}) == "pt"
    assert body_language({"language": " en "}) == "en"
    for body in ({}, {"language": None}, {"language": 1}, {"language": {"code": "pt"}}, {"language": "  "}):
        assert body_language(body) == "", body


def test_chat_endpoint_passes_only_the_app_language():
    # Not HA's own language: without one from the app the add-on uses "en",
    # like voice (an English command on a pt HA would miss HA's sentences).
    source = (REPO / "__init__.py").read_text()
    assert re.search(r"^\s*app_language = body_language\(data\)$", source, re.M)
    assert "language=app_language," in _addon_call("__init__.py")


def test_assist_agent_passes_the_user_input_language():
    assert "language=user_input.language," in _addon_call("conversation.py")


if __name__ == "__main__":
    test_language_is_sent_to_the_addon()
    test_no_language_is_left_out()
    test_a_language_that_is_not_text_is_left_out()
    test_body_language_is_the_app_language_only_when_it_is_text()
    test_chat_endpoint_passes_only_the_app_language()
    test_assist_agent_passes_the_user_input_language()
    print("ok")
