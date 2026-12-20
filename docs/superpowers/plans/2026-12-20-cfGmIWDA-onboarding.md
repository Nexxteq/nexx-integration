# Customer onboarding (card #55) — feature plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** an installer creates an invitation on the customer's box; the customer opens it in the Nexxteq app,
registers (name, email, username, password), logs in with HA's normal login, manages the account and can
recover a forgotten password by email.

**Architecture:** everything that touches accounts runs inside HA Core, in `nexx_integration` (new
`core/onboarding*.py`). Invitations are hashed in an HA `Store`. Unauthenticated `register`/`check`
(later `recover`/`reset`) views use high-entropy codes + a global failure limit. Users are created with HA's
own auth calls (the ones HA's Users screen uses). The app talks only to the customer's own HA URL. Recovery
email goes through the push relay (D2 = A). Spec: `docs/superpowers/specs/2026-12-20-cfGmIWDA-onboarding-design.md`.

**Tech stack:** Python (HA custom integration), Flutter app (nexxteq-mobile), Node relay (nexx-push-relay).

## Chunks

| # | Repo | Scope | Status |
|---|---|---|---|
| 1 | nexx-integration | Provisioning module, invitations (admin actions create/revoke/list), `POST /api/nexx/onboarding/check` + `/register` | done (box-tested v1.7.0-dev.55.1) |
| 2 | nexxteq-mobile | Join flow: "I have an invitation" on login, or the invitation link (universal/app link `app.nexxteq.com/join#h=&c=`, Q2 = B) → home address + code → create account → normal HA login. Server files in `docs/onboarding/` | done (box-tested 2026-12-20, branch `thomas/cfGmIWDA-onboarding` in nexx-app). Links work once the owner serves the files (see `docs/onboarding/README.md`) |
| 3 | nexxteq-mobile | Account screen: details, installation, sign out, change password (HA's `config/auth_provider/homeassistant/change_password`) | done (2026-12-20; "forgot password" entry comes with chunk 4) |
| 4 | nexx-integration + nexx-push-relay + nexxteq-mobile | Forgot password: `recover` / `reset` views, relay route `POST /v1/email/recovery-code` (Resend, off until key set), app screens | not started |
| 5 | beta box | Permission + isolation checks: non-admin user cannot manage users/integrations/add-ons; Nexx API per-user data works for a new user | not started |
| 6 | all | Installer docs, rollback notes, CLAUDE.md updates | not started |

## Chunk 1 — contract (pinned here, the app builds against it)

Both views: `requires_auth = False`, JSON body, JSON answer `{"error": "<text>", "code": "<code>"}` on failure.

`POST /api/nexx/onboarding/check` `{code}` → `200 {"valid": true, "expires_at": "<iso>"}`.

`POST /api/nexx/onboarding/register` `{code, name, email, username, password}` → `201 {"username": "<normalized>"}`.

| HTTP | code | when |
|---|---|---|
| 400 | `invalid_request` | body not JSON / field missing or not a string |
| 400 | `invalid_name` / `invalid_email` / `invalid_username` / `weak_password` | field rules below |
| 400 | `invalid_code` | unknown code (counts as a failure for the limiter) |
| 410 | `code_expired` / `code_used` | known code, no longer usable |
| 409 | `username_taken` / `email_taken` | |
| 429 | `rate_limited` | ≥ 10 failed code checks in the last 10 min (all callers together) |
| 503 | `not_ready` | integration not set up |

Field rules: name 1–64 chars after trim; email trimmed, ≤ 254, `^[^@\s]+@[^@\s]+\.[^@\s]+$`, stored lowercase;
username trimmed + lowercased, `^[a-z0-9._-]{3,32}$`; password 8–256 chars.
Code: either the link token (`c=` in the link, 22-char urlsafe, 128 bit) or the typed code (10 chars,
Crockford base32, shown `XXXXX-XXXXX`; input is uppercased, `-`/spaces removed, `O→0`, `I/L→1`).

Admin actions (response data):
- `nexx_integration.create_invitation` `{valid_days: 1–30 = 7, ha_url?: url, note?: text}` →
  `{invitation_id, code, link, expires_at}`. `ha_url` defaults to HA's external URL; none → error. `link` is null when `ha_url` is not https (the app refuses such links).
  Link: `https://app.nexxteq.com/join#h=<urlencoded ha_url>&c=<token>` (fragment: never sent to any server, so the token stays out of web/Cloudflare logs).
- `nexx_integration.revoke_invitation` `{invitation_id}`.
- `nexx_integration.list_invitations` → `{invitations: [{invitation_id, note, created_at, expires_at}]}` (open ones only).

What register does: field rules first (no limiter count) → under one lock: limiter → code valid
(unknown code counts as a failure) → email not used by an existing user → box has an owner (else 503
`not_ready`: HA would make the first user the owner/admin) → `provider.async_add_auth` (taken name →
`username_taken`, counts as a failure) → `hass.auth.async_create_user(name, group_ids=["system-users"])` →
credentials → link → assert not admin → mark invitation used + store `{user_id: email}` (saved before it
counts; any failure after `async_add_auth` removes the user and the auth again). After the lock:
`person.async_create_person`, best effort (a failure is logged, the answer is still 201).
`500 internal_error` for anything unexpected (details only in the HA log). When the limiter trips, HA logs
one warning "Customer onboarding paused …".

## Chunk 1 tasks

### Task 1: pure logic — `core/onboarding.py` (no HA imports)
**Files:** create `custom_components/nexx_integration/core/onboarding.py`, `tests/test_onboarding.py`.
- [ ] Tests first: code generation/normalisation (typed code round-trip, O/I/L mapping, dashes), field
  validation (each rule, each error code), `InvitationBook` with a fake store and injected `now`:
  create → find by token and by typed code, expired → `code_expired`, used → `code_used`, unknown →
  `invalid_code`, revoke, list open only, secrets never stored in clear (only sha256), email lookup ignores
  user ids that no longer exist, `FailureLimiter` (10 in 600 s, window slides).
- [ ] Run, see them fail; implement; run green. Commit `feat(onboarding): invitation book, code + field rules (card #55)`.

### Task 2: HA glue — `core/onboarding_ha.py` + views + actions
**Files:** create `core/onboarding_ha.py` (`HaAuthOps`: create/remove user, person), `core/onboarding_views.py`
(`OnboardingCheckView`, `OnboardingRegisterView`), `onboarding_actions.py` (`setup_onboarding(hass, entry)`:
store, book, views once, admin actions); modify `__init__.py` (call `setup_onboarding`), `services.yaml`,
`translations/en.json` if needed; tests `tests/test_onboarding_views.py` (fake hass/auth: success path,
each error code, rollback on failure, rate limit, non-admin group) and `tests/test_onboarding_real_ha.py`
(real HA auth provider; skipped when HA is not installed, as in CI).
- [ ] Tests first, fail, implement, green. Commit `feat(onboarding): register/check views + admin actions (card #55)`.

### Task 3: full suite on CI's Python (3.13) + real HA, review, docs
- [ ] `cd tests && python -m pytest -q -p no:cacheprovider` on 3.13 (CI deps) and in a venv with real HA.
- [ ] superpowers:code-reviewer; fix findings.
- [ ] CLAUDE.md: endpoints table + files. Commit.

### Task 4: box
- [ ] Dev tag `v1.7.0-dev.55.<n>` (manifest first), HACS install from the tag, HA restart.
- [ ] Live: create invitation (action), `check`, `register` a throwaway user, log in through `/auth/login_flow`
  as that user, confirm not admin (websocket `config/auth/list` refused for that user), revoke/list,
  rate limit. Delete the throwaway user + person (journal). Reset the box.

## Progress log
- 2026-12-20: spec approved (D1 A, D2 A, D3 chunks). Chunk 1 started on branch `thomas/cfGmIWDA-onboarding`.
- 2026-12-20: chunk 1 code done: 326 pass / 4 skipped (Python 3.13, CI deps) + 6 real-HA tests (HA 2026.2.3).
  Found by the real-HA test: HA makes the first non-system user the owner → register refuses on a box with no owner.
  Code review: no critical/important; fixed save-before-mutate, username probing counted by the limiter, trip warning.
- 2026-12-20: chunk 1 box test (HA 2026.12.2, v1.7.0-dev.55.1): invite → check → register → HA login as the new user; user is
  not admin/owner, admin calls refused (401/403), person linked, code single-use, revoke, limiter 429 at 10 + one warning.
  Box reset by restoring the config backup (the HA MCP cannot delete users).
- 2026-12-20: link moved to the #fragment (token never reaches a web server log); unit-tested, goes on the box with the next dev tag.
  Chunk 2 prepared: app preview + static `/join` page. Asked the owner: design OK? put `/join` on app.nexxteq.com?
- 2026-12-20: chunk 2 done. Owner: designs approved, links = universal/app links (B). App (nexx-app `thomas/cfGmIWDA-onboarding`):
  login link, code page, account page, done page, link listener (signed-in users only get "sign out first"), en+pt;
  1881 app tests pass. Integration: no link for a non-https home (`link: null`). Live on the box (v1.7.0-dev.55.2) from
  the iOS simulator: typed address + code → check → username taken shown → account created → HA login_flow as that
  user OK, not admin/owner, admin calls 401. Found: the failure limiter is global, so 10 bad codes in 10 min pause
  valid codes too (accepted design of chunk 1; revisit in chunk 5 if needed).
- 2026-12-20: chunk 3 done (nexx-app): Profile shows the home + "Change password" (HA's own WS command, current password
  required). Live as the non-admin test user: wrong current → `invalid_current_password`; right → old password no longer
  logs in, new one does. Note: HA keeps other sessions signed in after a password change (refresh tokens stay); the
  recovery reset (chunk 4) signs out every device as the spec says. 1890 app tests pass; review fixes applied.
