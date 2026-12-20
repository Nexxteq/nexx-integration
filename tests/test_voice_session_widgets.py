"""A voice session tells the add-on what the app can show, inside the LiveKit token."""
from __future__ import annotations

import importlib.util
import json
import sys
import types

import pytest

import ha_stubs

root = ha_stubs.load_root_package()


class _Token:
    """LiveKit's token builder: keeps the metadata."""

    metadata: dict = {}

    def __init__(self, *args):
        pass

    def with_metadata(self, text):
        _Token.metadata = json.loads(text)
        return self

    def with_identity(self, _):
        return self

    with_name = with_grants = with_identity

    def to_jwt(self):
        return "jwt"


class _LiveKit:
    def __init__(self, *args):
        async def create_room(request):
            pass

        self.room = types.SimpleNamespace(create_room=create_room)

    async def aclose(self):
        pass


@pytest.fixture
def open_voice(monkeypatch):
    """Post a body to the real HGAVoiceSessionView; only LiveKit itself is made up."""
    anything = lambda **kwargs: None  # noqa: E731
    api = types.SimpleNamespace(AccessToken=_Token, LiveKitAPI=_LiveKit, VideoGrants=anything,
                                CreateRoomRequest=anything, RoomAgentDispatch=anything)
    monkeypatch.setitem(sys.modules, "livekit", types.SimpleNamespace(api=api))
    spec = importlib.util.spec_from_file_location(
        f"{root.__name__}.core.voice_session_real", ha_stubs.REPO / "core" / "voice_session.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    nothing = lambda *args: None  # noqa: E731
    runtime = types.SimpleNamespace(store_ha_token=nothing, register_llm_api=nothing,
                                    unregister_llm_api=nothing, forget_ha_token=nothing)
    hass = types.SimpleNamespace(data={root.DOMAIN: {"runtime_data": runtime}},
                                 config=types.SimpleNamespace(language="en"))
    view = module.HGAVoiceSessionView(hass, "wss://lk", "key", "secret", "instance", "secret")

    class _Request(dict):
        headers: dict = {}

        def __init__(self, body):
            super().__init__()
            self._body = body

        async def json(self):
            return self._body

    async def post(**body):
        _Token.metadata = {}
        res = await view.post(_Request(body))
        assert res.status == 200
        return _Token.metadata

    return post


@pytest.mark.asyncio
async def test_what_the_app_can_show_goes_to_the_worker(open_voice):
    metadata = await open_voice(client_capabilities={"widgets": ["chart"]})
    assert metadata["client_capabilities"] == {"widgets": ["chart"]}


@pytest.mark.asyncio
async def test_an_old_app_gets_the_token_it_got_before(open_voice):
    metadata = await open_voice()
    assert set(metadata) == {"thread_id", "user_id", "instance_id", "instance_sig", "room_name", "exp"}


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [None, "chart", ["chart"], 1, {}, {"widgets": "chart"}, {"widgets": [1, None]}])
async def test_a_value_of_the_wrong_type_is_left_out(open_voice, bad):
    assert "client_capabilities" not in await open_voice(client_capabilities=bad)


@pytest.mark.asyncio
async def test_the_token_stays_small(open_voice):
    # It travels in the address of the LiveKit connection.
    metadata = await open_voice(client_capabilities={"widgets": ["chart", "x" * 5000] * 500, "other": "y" * 5000})
    assert len(json.dumps(metadata["client_capabilities"])) < 1000
