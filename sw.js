// Chrome installs a page as an app only when it has a service worker. This one changes nothing: every request
// goes to the computer as usual, so the remote never shows stale slides or points.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", () => {});
