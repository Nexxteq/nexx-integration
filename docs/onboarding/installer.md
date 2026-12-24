# Customer accounts: installer guide (card #55)

Customers create their own **non-admin** Home Assistant account from the Nexxteq app with an invitation.
Nobody at Nexxteq (and not the installer) sees or sets their password.

## Invite a customer
1. HA → Developer tools → Actions → `nexx_integration.create_invitation` (HA admins only).
   Options: `valid_days` (1–30, default 7), `note` (e.g. the person's name), `ha_url` (only if the home has no
   external URL set in Settings → System → Network; must be `https://` for a link).
2. The response has a **code** (`XXXXX-XXXXX`) and a **link** (`https://app.nexxteq.com/join#…`). Send either one.
   The customer opens the link on the phone (the app opens it), or taps "I have an invitation" on the login screen and
   types the home's address + the code.
3. The customer picks name, email, username and password. One invitation = one account; it is used up then.
- See open invitations: `nexx_integration.list_invitations`. Cancel one: `nexx_integration.revoke_invitation`.

## What a customer account can do
Use the app (devices, scenes, favorites, chat/voice) and change its own password (Profile). It cannot manage users,
integrations, add-ons, backups or invitations, and cannot send notifications. Checked on the beta box 2026-12-20.

## Forgot password
"Forgot password?" on the app's login screen: home address + the account's email → a 6-digit code by email (valid
15 min, 5 tries) → new password. All devices of that account are signed out. Works only for accounts made with an
invitation (they are the ones with an email). Other accounts: reset in HA → Settings → People → Users.
Needs the email service on the push relay (Resend key, see the feature plan "Owner steps").

## Limits and log lines (HA log, `nexx_integration`)
- `Customer onboarding paused for 10 minutes: too many failed attempts`: 10 wrong codes (invitation or reset) in
  10 minutes, from anyone. Invitations and resets wait 10 minutes; nothing to do.
- `Password recovery: could not send the code email: …`: the reason follows (e.g. `HTTP 503 email_unavailable` =
  email service not set up on the relay; `HTTP 404` = the Nexx API add-on is too old).
- At most 3 code emails per account per hour, 20 recovery requests per 10 minutes for the whole home.

## Removing a customer
HA → Settings → People → Users → delete the user (and the person). Their invitation stays used.

## Rollback
Install the previous integration version in HACS and restart HA. With an older integration the endpoints answer
404 and the app says "Your home doesn't accept invitations yet". Accounts already created stay normal HA users.
The invitation store is `.storage/nexx_integration.onboarding` (hashes + customer emails; delete it to forget them).
