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
| 4 | nexx-integration + nexx-push-relay + nexxteq-mobile | Forgot password: `recover` / `reset` views, relay route `POST /v1/email/recovery-code` (Resend, off until key set), app screens | done (2026-12-20): box-tested on integration v1.7.0-dev.55.4 + Nexx API v2.7.0-dev.55.1: HA → Nexx API → relay chain works, relay answers `email_unavailable` until the owner sets the Resend key; app screens live on the simulator. Waiting for owner: Resend |
| 5 | beta box | Permission + isolation checks: non-admin user cannot manage users/integrations/add-ons; Nexx API per-user data works for a new user | done (2026-12-20): as the new non-admin user: own Nexx API data OK (me, favorites add/remove, rooms); notifications/send + email/recovery-code 403; create_invitation 401; users, add-ons, backups unauthorized. Entity/device registry readable (HA default for every user). Global limiter kept (trade-offs in chunk 4) |
| 6 | all | Installer docs, rollback notes, CLAUDE.md updates | done (2026-12-20): `docs/onboarding/installer.md`, README, CLAUDE.md in integration, app, Nexx API; nexxteq-thomas `docs/ecosystem.md` |
| 7 | nexxteq-mobile | Owner decision 2026-12-20: admin-only "Invite someone" in Profile: optional note + validity (default 7 days) → code + link + Share; open invitations with Cancel. Uses the existing admin actions over HA WS `call_service` (`return_response`), `ha_url` = the app's home address. Non-admins don't see it; integration without the actions → "update the integration" | done (2026-12-21): nexx-app `thomas/cfGmIWDA-onboarding`; 1927 app tests; actions + real HA error codes checked on the box (v1.7.0-dev.55.5); admin flow in the app itself is checked in `/thomas-test` (Thomas has no admin login) |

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

## Chunk 4 — forgot password (contract)

Path of the code: box (integration) → Nexx API `POST /api/email/recovery-code` (HA admin token of the hidden
"Nexx Integration" system user, as `send_notification` does) → relay `POST /v1/email/recovery-code` (instance
auth) → Resend → customer's inbox. The new password never leaves the app → box path. Nobody stores the code in clear
(box keeps a sha256; relay and Nexx API keep nothing, log nothing).

Integration (unauthenticated, JSON, errors `{error, code}`):
- `POST /api/nexx/onboarding/recover` `{email, language?: en|pt}` → **always** `202 {"sent": true}` for a well-formed
  email (no account probing), also when the email is unknown or sending fails (warning in the HA log). If the email
  belongs to a customer account: new 6-digit code (replaces any open one), 15 min, 5 tries, single use; sent at most
  3 times per email per hour (beyond that: still 202, nothing sent). `400 invalid_email`, `429 rate_limited`
  (more than 20 recover calls in 10 min, all callers), `503 not_ready`.
- `POST /api/nexx/onboarding/reset` `{email, code, password}` → `200 {"username"}`. `400 invalid_email` /
  `weak_password` / `invalid_request`; `400 invalid_code` (wrong, none open, or used; a wrong try counts, 5 → the code is
  void; also counts for the shared failure limiter; an **expired** code answers the same `invalid_code`, so nothing tells a
  known email from an unknown one); `429 rate_limited`; `503 not_ready`.
  On success: HA password set through the homeassistant auth provider, **every refresh token of that user removed**
  (all devices signed out), the code voided.
- Box with no Nexx API / relay configured: recover still answers 202, the warning says why. The email is sent as an HA
  background task, so the answer time does not depend on whether the email is known.
- Known trade-offs (review, 2026-12-20): the failure limiter is global, so anyone can pause invitations + resets for
  10 min with 10 bad tries, and 20 recover calls pause recovery for 10 min; someone who knows a customer's email can use
  up that account's 3 sends/hour. Guessing budget: 15 tries per account per hour, 60 per hour overall (≈0.04% a day).
  Installer sees the pauses in the HA log. Revisit only if it happens in practice.

Nexx API: `POST /api/email/recovery-code` (HA admin only) `{email, code, language}` → relay; `202` / `503 relay_unavailable`
/ `502 email_failed`. Bodies never logged.

Relay: `POST /v1/email/recovery-code` (instance auth, per-IP limit) `{email ≤254, code ^\d{6}$, language en|pt}` →
`202 {"sent": true}`. Off (`503 email_unavailable`) until `RESEND_API_KEY` and `EMAIL_FROM` are set. Caps: 30 per
instance per day, 5 per email (hashed) per day, 500 overall per day → `429`. Resend failure → `502 email_failed`.
Never logs the address or code.

App: "Forgot password?" on the login screen (signed-in customers use Change password on Profile) → home address + email → "Send code"
→ code + new password ×2 → "Password changed" → normal HA login.

Owner steps (live email only): Resend account, verify nexxteq.com (SPF + DKIM), sender e.g. `no-reply@nexxteq.com`,
relay `.env`: `RESEND_API_KEY=…`, `EMAIL_FROM=Nexxteq <no-reply@nexxteq.com>`, restart the relay.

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
- 2026-12-20 (run 4): owner set up Resend (nexxteq.com verified) + relay `.env`. Live on the box (integration
  v1.7.0-dev.55.4, Nexx API v2.7.0-dev.55.2 = dev.55.1 code + docs): invite → register a test account with a disposable
  inbox → `recover` 202 → email from `Nexxteq <no-reply@nexxteq.com>` arrived in ~11 s (EN; PT also checked) → wrong
  code 400 → emailed code 200 → reused code 400 → old password refused, new password logs in. No address or code in the
  HA or Nexx API logs. Invitation-link files are live on app.nexxteq.com (AASA also on Apple's CDN; assetlinks has the
  Play app-signing SHA-256, now copied into `docs/onboarding/well-known/assetlinks.json`). Not checkable here: a link
  opening a signed app on a real device (needs Associated Domains on the App ID + a signed build).
- 2026-12-21: owner: the invite screen (decision of 2026-12-20 16:52) was missed before Staging. Chunk 7 added; both branches
  rebased on `main` (integration: manifest conflicts only, kept `main`'s version).
- 2026-12-21: chunk 7 done (nexx-app): Profile → "Invite someone" (admins only): note + validity → code + link (shown
  once) + Share/Copy; open invitations with Cancel; close guard while the code is unshared; en + pt. No integration code
  change. Box (integration v1.7.0-dev.55.5, merged with `main`): create_invitation with the app's `ha_url` returns
  {invitation_id, code, link, expires_at} as the app parses it; a non-admin's call gets `home_assistant_error`
  "Unauthorized" (found live, mapped to "only administrators"); a missing action gets `not_found` ("update the integration").
