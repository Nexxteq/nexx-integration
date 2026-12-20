> Approved by the owner on card #55, 2026-12-20 ("I agree with all, proceed"): D1 = A (link/QR carries HA URL + code), D2 = A (recovery email through the push relay + an email service), D3 = build in the 6 chunks of the feature plan.

# Card #55 — Customer onboarding: architecture assessment

Status: proposal for owner decision (2026-12-20). No code written yet.

## 1. What exists today (inspected)

| Piece | Today | Reuse for this card |
|---|---|---|
| App login | User types the full HA URL, then OAuth2 with HA Core (`/auth/authorize` in an in-app browser, HA's own login page). `client_id` = `https://app.nexxteq.com`, redirect `nexxteq://auth`. Tokens in secure storage. | Keep as is. After registration the customer logs in through this same flow with the new username + password. No parallel auth system. |
| Installation identity | Each home = its own HA URL. Push relay knows each box by an enrolled instance id + secret (nexx-api holds it). | The invitation carries the HA URL, so the code can only ever reach the box that made it. |
| Remote access | "Expose HA your way": Cloudflare tunnel / Nabu Casa / own proxy / LAN, all to HA `:8123`. Tunnel config lives on each host, outside every repo. | Untouched. New endpoints are HA Core views on the same URL, so every exposure method works with no tunnel change. |
| nexx_integration | Thin HA custom integration, registers HTTP views on HA Core (`/api/hga/*`, `/api/nexx_api/*`), already has an admin gate (`_is_privileged`). Public repo. | New small `onboarding` module + 4–5 views. Runs inside HA Core, so it has the local rights to create users. No admin token ever leaves the box. |
| Push relay (push.nexxteq.com) | Per-instance auth + rate limit, no payload logging. | Only if you choose email option A below: one new "send recovery email" route. |

## 2. How it would work

**Invitation (installer, on the box).** Admin-only HA service `nexx_integration.create_invitation`
(+ a "Create invitation" step in the integration's Configure dialog). It shows a one-time code and a
link/QR `https://app.nexxteq.com/join?h=<HA URL>&c=<code>` that opens the app. Code: 128-bit random
in the link, a short 10-character form for typing. Stored **hashed** in the integration's own HA
`Store` (HA's documented storage helper, not HA's auth files). Single use, expiry default 7 days
(option), revocable (`revoke_invitation` service), list of open invitations.

**Registration (app → the customer's own HA only).** New screens: Welcome → code (or opened from the
link) → name, email, username, password ×2 → done → normal HA login. The app POSTs to
`<HA URL>/api/nexx/onboarding/register`. Inside HA the module:
1. checks the code (hash, unused, unexpired), rate-limited;
2. creates the user in group `system-users` (= non-admin, asserted after creation);
3. adds username/password credentials with HA's own `homeassistant` auth provider and links them;
4. creates the matching `person`;
5. only then marks the invitation used. On any failure it removes what it created, so a retry never
   makes a duplicate. Clear error codes (invalid/expired/used code, username taken, weak password, …).

These are the exact calls HA's own `config/auth/create` + `config/auth_provider/homeassistant/create`
websocket handlers make internally (`hass.auth.async_create_user`, `HassAuthProvider.async_add_auth`,
`async_get_or_create_credentials`, `hass.auth.async_link_user`). They sit in one small module with
tests on HA 2024.10 (our minimum) and the current release.

**Account screen (app).** Details, installation (HA URL), sign out (revokes the refresh token),
change password (HA already has `config/auth_provider/homeassistant/change_password` for the
logged-in user, current password required: no new HA code), "forgot password".

**Forgot password.** App → `<HA URL>/api/nexx/onboarding/recover` with the email. The box always
answers "if this email is registered, a code was sent" (no account probing). If it matches, the box
makes a 6-digit one-time code (hashed, 15 min, 5 tries, single use) and has it **emailed** (see
decision 2). Customer types the code + new password in the app → `<HA URL>/.../reset` → box sets the
password with the auth provider, removes all the user's refresh tokens (signs out every device),
voids other open codes. The new password goes only to the box.

## 3. HA limits and security facts you should know (nothing silently substituted)

1. **Internal HA APIs.** There is no public HA API that lets a non-admin create a user. The
   provisioning uses HA's internal auth calls listed above (stable for years, same calls HA's own UI
   uses), isolated in one module with version tests. A future HA release could change them; the
   tests catch that before a release.
2. **Unauthenticated endpoints on a public HA.** register/recover/reset must work before the customer
   has an account, so they are open endpoints on HA Core. Protection: high-entropy codes, per-IP +
   global rate limits, lockout. Behind a Cloudflare tunnel HA sees one IP for everyone unless
   `trusted_proxies` is set, so the global limit is what really protects; it is set low (e.g.
   10 attempts / 10 min) because real registrations are rare.
3. **Cloudflare sees the password.** When a home is exposed through a Cloudflare tunnel, TLS ends at
   Cloudflare's edge, so registration and reset passwords are readable by Cloudflare in transit —
   exactly like HA's normal login page today. Nexxteq's own servers never receive it. Only a home
   exposed without a TLS-terminating proxy (own certificate on HA, Nabu Casa) avoids that.
4. **Non-admin ≠ restricted.** HA has no per-entity permissions for normal users: a non-admin
   customer sees and controls **every** entity and can call any service not marked admin-only. They
   cannot manage users, integrations, add-ons or system settings (HA enforces that; I will test it).
   Fine for one household; it is not a way to hide devices from a customer.
5. **HA users have no email.** The email ↔ user link is stored on the box (integration Store), deleted
   with the user. Personal data stays in the home.
6. **HA cannot send email by itself.** Something must deliver the recovery code → decision 2.
7. **Installer generates invites on the box**, as an HA admin (Settings/Developer tools or the
   Configure dialog). Generating them from the installer portal (card #37) is a later add-on.

## 4. Decisions for you

**D1 — How the app finds the right home.**
- **A (recommended):** the invitation is a link/QR that carries the HA URL + code; the typed form asks
  for the HA URL + code. No Nexxteq server involved; cross-home use is impossible by design.
- B: short code only, resolved to the home's URL by the push relay. Nicer to type, but Nexxteq's
  server then maps codes to homes and becomes part of onboarding.

**D2 — Who sends the recovery email.**
- **A (recommended):** the push relay sends it through a transactional email service (e.g. Resend,
  free up to 3,000 emails/month; Postmark/SES similar). The box asks the relay with its existing
  per-instance auth. The relay and the email service see the address and the 6-digit code, **never
  the password**; nothing is stored, nothing logged. One account, one key, all homes.
- B: SMTP set up per home by the installer (e.g. the customer's ISP or Gmail app password). No
  Nexxteq involvement, but every install needs SMTP secrets on the box and works only if set up.
- C: no email for now. The installer issues a reset code (same mechanism as invitations). Email later.

**D3 — Scope order.** One card, built in chunks on the feature plan: (1) provisioning module + invites,
(2) app registration, (3) account screen + change password, (4) recovery, (5) permission and
isolation tests on the beta box, (6) docs + rollback. I would start chunk 1 right after your answer.

## 5. Access you need to create (only for D2 = A)

1. An account with the email service (Resend recommended).
2. Verify the sending domain `nexxteq.com` there (add its SPF + DKIM DNS records).
3. Choose the sender address (e.g. `no-reply@nexxteq.com`).
4. Put the API key in the relay server `.env` (I'll name the variable in the plan; I never see it).

Nothing else: GitHub, the beta box (HA MCP) and the simulator already cover everything. The
customer login on the box I test myself through HA's login API with a throwaway user (deleted at
park/reset). The real email arriving in an inbox and the app on a phone are checked with you in
`/thomas-test`.

## 6. Rollback

Integration: the onboarding module is off until an invitation exists; HACS → previous version
removes the endpoints. Users created stay normal HA users (delete them in Settings → People if
needed). App: screens only, previous build has no onboarding. Relay: route off when no email key set.
