# Mobile security patch

These files are the changed files from the Expo/React Native application. Apply them at the same paths in the mobile source tree. The full app is maintained locally in `lift-mobile`; this directory records the security changes alongside the matching server patch until the mobile repository is published.

Replace the mobile `package.json` and `package-lock.json` together and copy `vendor/decode-uri-component/` before running `npm ci`; the patched decoder is referenced through a local package override.

Deploy the server account endpoint and bearer checks before shipping a mobile build from these sources. Older local profiles without a server token cannot be authenticated and need to pair their devices again.
