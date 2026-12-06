# Changelog

## 2026-12-06 — Security hardening (source changes)

- Added server-issued mobile account IDs and bearer secrets. Account device lists, screenshots, themes, slideshows, and mobile pairing claims now require ownership verification.
- Required the separate polling secret before a pairing response can reveal a device token. Claim responses no longer include device credentials.
- Added JWT and panel ownership checks for media upload, update, and deletion. Media filenames are generated as UUIDs, upload size and bulk counts are bounded, and deletion is constrained to the panel's media directory.
- Replaced unsafe HTML insertion of media names and escaped theme schedule titles in the editor.
- Added the corresponding React Native client changes under `mobile_patch/`: SecureStore-backed server account token, authenticated account requests and screenshots, retry on registration failure, and HTTPS fallback.
- Decoded and re-encoded mobile slideshow images as JPEG before publishing them. Uploads use the public HTTPS host.
- Restricted CORS origins, disabled public API documentation by default, made metrics opt-in, corrected static path containment, and configured nginx upstream certificate verification, response headers, and request throttling.
- Refreshed the editor dependency lockfile and pinned a fixed `qs` release; the production dependency audit now reports zero findings.
- Refreshed the Expo 57 mobile lockfile and included a CommonJS compatibility build of patched `decode-uri-component` plus a scoped `minimatch` override; mobile production dependency audit now reports zero findings.

### Deployment notes

These are source changes. The live server must receive the backend and nginx configuration before a mobile build using server-issued accounts is released. Existing unverified local mobile profiles require pairing again. The database and application credentials identified in the audit still need rotation on the live server; source changes alone cannot revoke leaked values. See `docs/security-deployment.md`.
