# Label-driven Assist Exposure Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the Nexx assistant's visible + actionable entity set equal the set of entities carrying the `nexxteq_expose` label, by reconciling Home Assistant's `"conversation"` exposure to mirror that label.

**Architecture:** A pure planner (`exposure_plan.py`, no imports) computes the minimal set of exposure changes; an HA-facing module (`label_exposure.py`) resolves labeled entities, applies changes via `async_expose_entity`, and wires an initial + event-driven + on-demand reconcile. No LLM call site changes — they already pass `assistant=conversation.DOMAIN`, and HA gates both the api_prompt and tool execution on that exposure.

**Tech Stack:** Python 3.11, Home Assistant custom-integration APIs (`exposed_entities`, `entity_registry`, `label_registry`, `helpers.event`), pytest (pure-logic tests only).

**Branch:** `feat/label-driven-exposure` in the `nexxteq-integration` repo. Run commands from that repo root (`~/Code/nexxteq-integration`). The package files (`const.py`, `__init__.py`, etc.) live at the repo root (this dir deploys to `custom_components/nexx_integration/`).

**Spec:** `docs/superpowers/specs/2026-09-06-label-driven-exposure-design.md`

**Testing reality:** the repo has no HA test harness and HA is not importable in a light venv. Only the pure planner is auto-tested (loaded by file path, HA-free). The HA-facing functions carry a **manual verification** checklist to run on the live instance — this is intentional per the spec, not a placeholder.

---

## File structure

| File | Responsibility |
|------|----------------|
| `const.py` | + `EXPOSE_LABEL = "nexxteq_expose"` |
| `exposure_plan.py` (new) | Pure `plan_exposure_changes(...)` — zero imports, unit-tested |
| `label_exposure.py` (new) | `resolve_labeled_entities`, `reconcile_exposure`, `setup_label_exposure` (HA-facing) |
| `__init__.py` | Call `setup_label_exposure(hass, entry)` in `async_setup_entry` |
| `manifest.json` | + `"after_dependencies": ["homeassistant"]` |
| `tests/test_exposure_plan.py` (new) | File-path-loads `exposure_plan.py`; no HA import |

---

### Task 1: Scaffolding — test venv + `EXPOSE_LABEL` constant

**Files:**
- Modify: `const.py`
- Create: `tests/` (dir)

- [ ] **Step 1: Create a minimal test venv (pytest only, no HA)**

Run:
```bash
python3.11 -m venv .venv
.venv/bin/pip install -q pytest
.venv/bin/python -m pytest --version
```
Expected: prints a pytest version, no error.

- [ ] **Step 2: Add the label constant**

Append to `const.py` (after the existing constants):
```python
# Entity label that gates Assist exposure. Entities carrying this label are
# exposed to the "conversation" assistant; all others are unexposed.
EXPOSE_LABEL: Final[str] = "nexxteq_expose"
```

- [ ] **Step 3: Commit**

```bash
git add const.py .venv/.gitignore 2>/dev/null; git add const.py
printf '.venv/\n' >> .gitignore 2>/dev/null || printf '.venv/\n' > .gitignore
git add .gitignore const.py
git commit -m "chore: add EXPOSE_LABEL const + pytest venv, ignore .venv"
```
(If `.gitignore` already ignores `.venv/`, the append is harmless — verify with `git status` that `.venv/` is not staged.)

---

### Task 2: Pure exposure planner (`exposure_plan.py`)

**Files:**
- Create: `exposure_plan.py`
- Test: `tests/test_exposure_plan.py`

- [ ] **Step 1: Write the failing test**

`tests/test_exposure_plan.py`:
```python
"""Load the pure planner by file path so we don't trigger the package __init__
(which imports Home Assistant, unavailable in this venv)."""
import importlib.util
from pathlib import Path

_MOD_PATH = Path(__file__).resolve().parent.parent / "exposure_plan.py"
_spec = importlib.util.spec_from_file_location("exposure_plan", _MOD_PATH)
exposure_plan = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(exposure_plan)
plan_exposure_changes = exposure_plan.plan_exposure_changes


def test_exposes_labeled_currently_unexposed():
    changes = plan_exposure_changes(["light.a", "light.b"], {"light.a"}, lambda e: False)
    assert changes == [("light.a", True)]


def test_unexposes_unlabeled_currently_exposed():
    changes = plan_exposure_changes(["light.a", "light.b"], {"light.a"}, lambda e: True)
    assert changes == [("light.b", False)]


def test_no_change_when_already_correct():
    exposed = {"light.a"}
    changes = plan_exposure_changes(["light.a", "light.b"], {"light.a"}, lambda e: e in exposed)
    assert changes == []


def test_mixed_only_returns_diffs_in_order():
    # a: labeled+off -> expose; b: unlabeled+on -> unexpose;
    # c: labeled+on -> no-op; d: unlabeled+off -> no-op
    exposed = {"light.b", "light.c"}
    changes = plan_exposure_changes(
        ["light.a", "light.b", "light.c", "light.d"],
        {"light.a", "light.c"},
        lambda e: e in exposed,
    )
    assert changes == [("light.a", True), ("light.b", False)]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_exposure_plan.py -q`
Expected: FAIL — `FileNotFoundError`/`spec is None` because `exposure_plan.py` doesn't exist yet.

- [ ] **Step 3: Write minimal implementation**

`exposure_plan.py`:
```python
"""Pure exposure-reconcile planning — no Home Assistant imports.

Kept import-free so it can be unit-tested standalone (loaded by file path in
tests, bypassing the package __init__ that imports Home Assistant).
"""
from __future__ import annotations

from typing import Callable


def plan_exposure_changes(
    all_entity_ids: list[str],
    labeled: set[str],
    current_exposed: Callable[[str], bool],
) -> list[tuple[str, bool]]:
    """Return the minimal [(entity_id, should_expose)] list.

    Desired exposure for an entity is ``entity_id in labeled``. Only entities
    whose current exposure differs from desired are returned (order preserves
    ``all_entity_ids``).
    """
    changes: list[tuple[str, bool]] = []
    for entity_id in all_entity_ids:
        desired = entity_id in labeled
        if current_exposed(entity_id) != desired:
            changes.append((entity_id, desired))
    return changes
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_exposure_plan.py -q`
Expected: PASS (4 passed).

- [ ] **Step 5: Commit**

```bash
git add exposure_plan.py tests/test_exposure_plan.py
git commit -m "feat: pure plan_exposure_changes core + tests"
```

---

### Task 3: HA-facing module (`label_exposure.py`)

**Files:**
- Create: `label_exposure.py`

No automated test (requires HA). Verify by import-lint + a manual instance check (Step 3).

- [ ] **Step 1: Write the module**

`label_exposure.py`:
```python
"""Keep HA's "conversation"-assistant exposure mirrored to the EXPOSE_LABEL label.

Every LLMContext in this integration is built with assistant=conversation.DOMAIN,
and HA gates both the api_prompt (homeassistant/components/homeassistant/llm.py)
and tool execution (helpers/intent.py async_match_targets) on that assistant's
exposure. So making the "conversation" exposure equal the labeled set scopes the
assistant to labeled entities with no change to any LLM call site.
"""
from __future__ import annotations

import logging

from homeassistant.components.conversation import DOMAIN as CONVERSATION_DOMAIN
from homeassistant.components.homeassistant.exposed_entities import (
    async_expose_entity,
    async_should_expose,
)
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, label_registry as lr
from homeassistant.helpers.event import async_call_later

from .const import DOMAIN, EXPOSE_LABEL
from .exposure_plan import plan_exposure_changes

_LOGGER = logging.getLogger(__name__)
_DEBOUNCE_SECONDS = 1.0


@callback
def resolve_labeled_entities(hass: HomeAssistant) -> set[str] | None:
    """Entity IDs whose own labels include EXPOSE_LABEL, or None if the label
    does not exist in the label registry."""
    label = lr.async_get(hass).async_get_label_by_name(EXPOSE_LABEL)
    if label is None:
        return None
    label_id = label.label_id
    ent_reg = er.async_get(hass)
    return {
        entry.entity_id
        for entry in ent_reg.entities.values()
        if label_id in entry.labels
    }


@callback
def reconcile_exposure(hass: HomeAssistant) -> None:
    """Set "conversation" exposure equal to the labeled set (applies diffs only)."""
    labeled = resolve_labeled_entities(hass)
    if labeled is None:
        _LOGGER.warning(
            "Label %r not found; skipping Assist exposure reconcile", EXPOSE_LABEL
        )
        return

    ent_reg = er.async_get(hass)
    all_ids = list(ent_reg.entities.keys())

    def _current(entity_id: str) -> bool:
        try:
            return async_should_expose(hass, CONVERSATION_DOMAIN, entity_id)
        except KeyError:
            # exposed_entities store not initialized yet — treat as not exposed
            return False

    changes = plan_exposure_changes(all_ids, labeled, _current)
    for entity_id, should in changes:
        try:
            async_expose_entity(hass, CONVERSATION_DOMAIN, entity_id, should)
        except Exception:  # noqa: BLE001 — one bad entity must not abort the reconcile
            _LOGGER.exception("Failed to set exposure for %s", entity_id)

    _LOGGER.info(
        "Assist exposure reconcile: %d changed, %d labeled of %d entities",
        len(changes),
        len(labeled),
        len(all_ids),
    )


@callback
def setup_label_exposure(hass: HomeAssistant, entry) -> None:
    """Wire the label->exposure reconcile: initial run + live resync + service."""
    _debounce_cancel: list = []

    @callback
    def _reconcile_now(*_: object) -> None:
        reconcile_exposure(hass)

    @callback
    def _debounced(*_: object) -> None:
        while _debounce_cancel:
            _debounce_cancel.pop()()
        _debounce_cancel.append(
            async_call_later(hass, _DEBOUNCE_SECONDS, _reconcile_now)
        )

    # Initial reconcile: run now if HA is already running, else after start
    # (so the exposed_entities store, owned by the `homeassistant` integration,
    # is initialized).
    if hass.state is CoreState.running:
        reconcile_exposure(hass)
    else:
        entry.async_on_unload(
            hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _reconcile_now)
        )

    # Live resync on entity/label registry changes (debounced).
    entry.async_on_unload(
        hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, _debounced)
    )
    entry.async_on_unload(
        hass.bus.async_listen(lr.EVENT_LABEL_REGISTRY_UPDATED, _debounced)
    )

    # Manual on-demand resync service.
    async def _handle_resync(call) -> None:
        reconcile_exposure(hass)

    hass.services.async_register(DOMAIN, "resync_exposure", _handle_resync)
    entry.async_on_unload(
        lambda: hass.services.async_remove(DOMAIN, "resync_exposure")
    )
```

- [ ] **Step 2: Byte-compile to catch syntax/name errors (no HA needed)**

Run: `.venv/bin/python -m py_compile label_exposure.py exposure_plan.py`
Expected: no output (success). This does not import HA — it only compiles.

- [ ] **Step 3: Commit**

```bash
git add label_exposure.py
git commit -m "feat: label_exposure module (resolve/reconcile/setup)"
```

---

### Task 4: Wire into setup + manifest

**Files:**
- Modify: `__init__.py` (import + call in `async_setup_entry`, near the view registrations ending ~line 841)
- Modify: `manifest.json`

- [ ] **Step 1: Import the setup helper**

In `__init__.py`, add to the local imports block (near `from .native_intent import try_native_intent`, around line 49):
```python
from .label_exposure import setup_label_exposure
```

- [ ] **Step 2: Call it in `async_setup_entry`**

In `__init__.py`, inside `async_setup_entry` (defined at line 743), add this line immediately BEFORE the platform forward call `await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)` (line 881):
```python
    # Mirror HA's "conversation" Assist exposure to the EXPOSE_LABEL label.
    setup_label_exposure(hass, entry)
```

- [ ] **Step 3: Add the manifest dependency**

In `manifest.json`, add an `"after_dependencies"` key so the `homeassistant` integration (which owns the exposed_entities store) is set up first. The result should read:
```json
  "dependencies": ["conversation"],
  "after_dependencies": ["homeassistant"],
```
(Insert the `after_dependencies` line directly after the existing `"dependencies"` line; keep valid JSON — comma after the `dependencies` array.)

- [ ] **Step 4: Validate the manifest is still valid JSON**

Run: `.venv/bin/python -c "import json; json.load(open('manifest.json')); print('manifest ok')"`
Expected: `manifest ok`.

- [ ] **Step 5: Byte-compile the changed module**

Run: `.venv/bin/python -m py_compile __init__.py`
Expected: no output (success).

- [ ] **Step 6: Commit**

```bash
git add __init__.py manifest.json
git commit -m "feat: wire label-driven exposure into setup + manifest dep"
```

---

### Task 5: Manual end-to-end verification on the live HA instance

**Files:** none (verification only). Deploy the branch to the HA instance first (rsync per the deploy dashboard: repo → `/homeassistant/custom_components/nexx_integration/`), then restart HA Core so the integration reloads.

- [ ] **Step 1: Create the label and reload**

In HA UI → Settings → Labels, create a label named exactly `nexxteq_expose` (if it doesn't exist). Assign it to 2–3 known entities (e.g. `light.kitchen_lights`). Restart HA Core.

- [ ] **Step 2: Confirm the initial reconcile ran**

Check the add-on/integration log for the reconcile line:
```bash
ssh root@HA "ha core logs" | grep "Assist exposure reconcile"
```
Expected: a line like `Assist exposure reconcile: N changed, M labeled of K entities` with `M` == the number of entities you labeled.

- [ ] **Step 3: Confirm exposure matches the label**

In HA UI → Settings → Voice assistants → Expose, verify: the labeled entities are exposed to Assist, and entities you did NOT label are now unexposed. (Authoritative reconcile: unlabeled → unexposed.)

- [ ] **Step 4: Confirm the prompt/tools follow (the real goal)**

Pull the tools/prompt the integration would send and confirm only labeled entities appear:
```bash
# From a machine with the user's HA token:
curl -s -H "Authorization: Bearer $HA_TOKEN" "$HA_URL/api/hga/tools" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d['api_prompt'][:2000])"
```
Expected: the `api_prompt` lists only the labeled entities (and their areas/domains), not the full house.

- [ ] **Step 5: Confirm live resync**

Add the `nexxteq_expose` label to one more entity in the UI (do NOT restart). Within ~2s, re-check the log for a new `Assist exposure reconcile` line, and confirm the new entity is now exposed. Then call the manual service to prove it works too: Developer Tools → Actions → `nexx_integration.resync_exposure` → Perform action; confirm another reconcile line appears.

- [ ] **Step 6: Confirm fail-safe**

(Optional, on a scratch setup) Delete the `nexxteq_expose` label entirely and restart. Expected log: `Label 'nexxteq_expose' not found; skipping Assist exposure reconcile`, and existing exposure is left untouched (not wiped).

- [ ] **Step 7: Commit any fixups**

If Steps 1–6 surfaced fixes, apply and commit them:
```bash
git add -A && git commit -m "fix: label-driven exposure verification fixups"
```

---

## Self-review

**Spec coverage:**
- Mechanism: reconcile "conversation" exposure to the label → Tasks 3, 4. ✓
- No LLM call-site changes → Task 4 only adds a setup call + import; call sites untouched. ✓
- `EXPOSE_LABEL="nexxteq_expose"` in `const.py` → Task 1. ✓
- Pure `plan_exposure_changes`, unit-tested without HA → Task 2. ✓
- `resolve_labeled_entities` via `RegistryEntry.labels`, entity-level only → Task 3. ✓
- Authoritative reconcile (unlabeled → unexposed, diff-only writes) → Task 2 (planner) + Task 3 (`reconcile_exposure` over all registry entities). ✓
- Fail-safe on missing label → Task 3 (`resolve` returns None; `reconcile` warns & returns). ✓
- Wiring: initial deferred to `EVENT_HOMEASSISTANT_STARTED`, debounced entity/label listeners, `resync_exposure` service, `entry.async_on_unload` → Task 3 (`setup_label_exposure`) + Task 4. ✓
- `after_dependencies: ["homeassistant"]` → Task 4. ✓
- Testing posture: pure logic auto-tested, HA wiring manual → Tasks 2 (auto) + 5 (manual). ✓

**Placeholder scan:** No TBD/TODO. Task 5 is explicitly manual verification (not a code placeholder) because no HA harness exists — consistent with the spec's stated testing posture.

**Type consistency:** `plan_exposure_changes(all_entity_ids: list[str], labeled: set[str], current_exposed: Callable[[str], bool]) -> list[tuple[str, bool]]` is defined in Task 2 and called identically in Task 3. `resolve_labeled_entities(hass) -> set[str] | None`, `reconcile_exposure(hass) -> None`, `setup_label_exposure(hass, entry) -> None`, `EXPOSE_LABEL`, and the `"conversation"` assistant string (`CONVERSATION_DOMAIN`) are used consistently across Tasks 1, 3, 4. Service id `resync_exposure` under `DOMAIN` (`nexx_integration`) matches the spec's `nexx_integration.resync_exposure`.
