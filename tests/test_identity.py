"""The chat endpoint must use the authenticated HA user, never a body user_id.

Loads core/identity.py by path (the repo's flat layout + HA-dependent
core/__init__.py break normal imports in this venv). Runnable directly:

    ./.venv/bin/python tests/test_identity.py
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"


def _load():
    spec = importlib.util.spec_from_file_location("identity", REPO / "core" / "identity.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["identity"] = mod  # dataclasses look their module up here
    spec.loader.exec_module(mod)
    return mod


def test_uses_authenticated_user():
    assert _load().resolve_request_user_id(SimpleNamespace(id="real-user")) == "real-user"


def test_no_user_is_default():
    assert _load().resolve_request_user_id(None) == "default_user"


def test_chat_view_ignores_body_user_id():
    source = (REPO / "__init__.py").read_text()
    assert 'data.get("user_id")' not in source
    assert "identity_from_request(request)" in source


if __name__ == "__main__":
    test_uses_authenticated_user()
    test_no_user_is_default()
    test_chat_view_ignores_body_user_id()
    print("ok")
