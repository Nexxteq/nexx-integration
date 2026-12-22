"""Buttons in the chat: what the app can show and a tapped button go to the
add-on, and the add-on's widgets come back next to the text.

The integration only carries them. It must not turn a bad value into a failed
chat (the add-on answers 422 to a field of the wrong type).
"""
from __future__ import annotations

import json
import types

import pytest

import ha_stubs

root = ha_stubs.load_root_package()

CHOICE = {"v": 1, "id": "w_1", "type": "choice", "question": "Qual?",
          "options": [{"id": "1", "label": "Frente"}, {"id": "2", "label": "Trás"}]}


class _AddonResponse:
    def __init__(self, body):
        self._body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def raise_for_status(self):
        pass

    async def json(self):
        return self._body


class _Request:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


@pytest.fixture
def chat(monkeypatch):
    """Post a body to the real HGAChatView; the add-on's HTTP answer is canned."""
    from importlib import import_module

    client = import_module(f"{root.__name__}.core.addon_client").AddonClient("http://addon:5001")
    state = types.SimpleNamespace(sent=[], answer={"response": "Qual?", "conversation_id": "c"})

    class _Session:
        def post(self, url, json):
            state.sent.append(json)
            return _AddonResponse(state.answer)

    async def _get_session():
        return _Session()

    client._get_session = _get_session
    runtime = types.SimpleNamespace(
        addon_client=client, register_llm_api=lambda *a: None, unregister_llm_api=lambda *a: None,
        pop_native_exchanges=lambda *a: [])
    hass = types.SimpleNamespace(
        data={root.DOMAIN: {"runtime_data": runtime}}, config=types.SimpleNamespace(language="en"))
    monkeypatch.setattr(root, "identity_from_request", lambda request: types.SimpleNamespace(
        user_id="u", ha_token="t", context=None))

    async def post(**body):
        res = await root.HGAChatView(hass).post(_Request(
            {"text": "Trás", "conversation_id": "c", **body}))
        return res.status, json.loads(res.text)

    state.post = post
    return state


@pytest.mark.asyncio
async def test_capabilities_and_the_tap_reach_the_addon(chat):
    status, _ = await chat.post(client_capabilities={"widgets": ["choice"]},
                                widget_reply={"widget_id": "w_1", "option_id": "2"})
    assert status == 200
    assert chat.sent[0]["client_capabilities"] == {"widgets": ["choice"]}
    assert chat.sent[0]["widget_reply"] == {"widget_id": "w_1", "option_id": "2"}


@pytest.mark.asyncio
async def test_an_old_app_sends_and_gets_what_it_did_before(chat):
    status, body = await chat.post()
    assert status == 200
    assert "client_capabilities" not in chat.sent[0]
    assert "widget_reply" not in chat.sent[0]
    assert body == {"response": "Qual?", "conversation_id": "c"}


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [None, "choice", ["choice"], 1, {}])
async def test_a_value_of_the_wrong_type_is_left_out(chat, bad):
    status, _ = await chat.post(client_capabilities=bad, widget_reply=bad)
    assert status == 200
    assert "client_capabilities" not in chat.sent[0]
    assert "widget_reply" not in chat.sent[0]


@pytest.mark.asyncio
async def test_widgets_come_back_next_to_the_text(chat):
    chat.answer = {"response": "Qual?", "conversation_id": "c", "widgets": [CHOICE]}
    _, body = await chat.post(client_capabilities={"widgets": ["choice"]})
    assert body == {"response": "Qual?", "conversation_id": "c", "widgets": [CHOICE]}


@pytest.mark.asyncio
@pytest.mark.parametrize("widgets", [None, [], "x", {}])
async def test_no_widgets_key_without_a_list_of_widgets(chat, widgets):
    chat.answer = {"response": "Qual?", "widgets": widgets}
    _, body = await chat.post()
    assert body == {"response": "Qual?", "conversation_id": "c"}


def test_assist_agent_speaks_only_the_text():
    # HA Assist has no buttons: it declares none and uses only the reply text.
    source = (ha_stubs.REPO / "conversation.py").read_text()
    assert "client_capabilities" not in source
    assert 'async_set_speech(reply.get("response", ""))' in source
