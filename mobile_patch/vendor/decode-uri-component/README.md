# decode-uri-component 0.5.1 compatibility build

The upstream 0.5.1 security fix uses ESM, while Expo Router 57 depends on `query-string` 7, which calls the package through CommonJS. This vendored build keeps upstream 0.5.1 decoding logic and exports the same function through CommonJS. The upstream MIT license is included.

Remove this compatibility package when the app upgrades to an Expo Router release whose query parser no longer requires the old CommonJS interface.
