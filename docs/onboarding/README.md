# Invitation link files for app.nexxteq.com (card #55)

Serve these on `https://app.nexxteq.com` (HTTPS, no redirects):

| File here | URL | Content-Type |
|---|---|---|
| `well-known/apple-app-site-association` | `/.well-known/apple-app-site-association` | `application/json` |
| `well-known/assetlinks.json` | `/.well-known/assetlinks.json` | `application/json` |
| `join.html` | `/join` | `text/html` |

- `apple-app-site-association`: team `N24FFXYYPV`, bundle `com.nexxteq.app`, path `/join`.
  The App ID needs the **Associated Domains** capability (Apple Developer → Identifiers).
- `assetlinks.json`: put the **App signing key** SHA-256 from Play Console → App integrity →
  App signing (not the upload key) in place of `REPLACE_WITH_PLAY_APP_SIGNING_SHA256`.
  For a locally signed build, add its SHA-256 as a second entry.
- `join.html`: shown only when the app is not installed (or the link opens inside another app).
- Check: `curl -sI https://app.nexxteq.com/.well-known/apple-app-site-association` → 200, JSON;
  Apple's CDN: `https://app-site-association.cdn-apple.com/a/v1/app.nexxteq.com`;
  Android: `adb shell pm get-app-links com.nexxteq.app` → `app.nexxteq.com: verified`.

The invitation sits after `#` in the link, so it never reaches this server or its logs.
