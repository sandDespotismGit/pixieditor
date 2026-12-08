# Changelog

## 2026-12-08 — Monitoring screenshot recovery

- Restored API access for the packaged `ipanel://app` player origin. Without it, media and widget requests failed and monitoring faithfully captured empty placeholders. Restarted the two affected panels and verified fresh screenshots show video and data.

## 2026-12-06 — Security hardening (source changes)

- Replaced the expired public-site certificate with an automatically renewed Let's Encrypt certificate for `i-panel.pro` and `www.i-panel.pro`. Raised nginx upstream certificate verification depth to 3 so verified `/api/` requests reach the backend instead of returning 502.
- Published Grafana under the administration site's HTTPS path, bound its internal HTTP port to loopback, removed the default administrator password, and provisioned an individual editor account. Credentials remain outside the repository.

- Added server-issued mobile account IDs and bearer secrets. Account device lists, screenshots, themes, slideshows, and mobile pairing claims now require ownership verification.
- Required the separate polling secret before a pairing response can reveal a device token. Claim responses no longer include device credentials.
- Added JWT and panel ownership checks for media upload, update, and deletion. Media filenames are generated as UUIDs, upload size and bulk counts are bounded, and deletion is constrained to the panel's media directory.
- Replaced unsafe HTML insertion of media names and escaped theme schedule titles in the editor.
- Added the corresponding React Native client changes under `mobile_patch/`: SecureStore-backed server account token, authenticated account requests and screenshots, retry on registration failure, and HTTPS fallback.
- Decoded and re-encoded mobile slideshow images as JPEG before publishing them. Uploads use the public HTTPS host.
- Restricted CORS origins, disabled public API documentation by default, made metrics opt-in, corrected static path containment, and configured nginx upstream certificate verification, response headers, and request throttling.
- Refreshed the editor dependency lockfile and pinned a fixed `qs` release; the production dependency audit now reports zero findings.
- Refreshed the Expo 57 mobile lockfile and included a CommonJS compatibility build of patched `decode-uri-component` plus a scoped `minimatch` override; mobile production dependency audit now reports zero findings.
- Rebased media and nginx changes onto the live server versions, preserving background uploads, video compression, and `/lift-api/`. Added a monitoring router patch that reads database and remote-console secrets from environment variables and uses loopback for the remote console.
- Removed hardcoded remote-console admin and agent tokens, narrowed its CORS policy, and use constant-time token checks. The monitoring database and remote-console administrator credentials were rotated on the live server; the agent token remains until panel agents can be updated.

### Deployment notes

The live API and nginx are running with the deployed core security settings, and the monitoring database and remote-console administrator credentials were rotated. Mobile account and media authorization changes remain source only until the corresponding client and editor releases are ready. Existing unverified mobile profiles require pairing again. The remote agent token must be rotated across agents. See `docs/security-deployment.md`.
