/// <reference lib="webworker" />
import { cleanupOutdatedCaches, createHandlerBoundToURL, precacheAndRoute } from 'workbox-precaching'
import { clientsClaim } from 'workbox-core'
import { NavigationRoute, registerRoute } from 'workbox-routing'
const sw = globalThis as unknown as ServiceWorkerGlobalScope

// Workbox injects this placeholder during the production PWA build.
// @ts-expect-error __WB_MANIFEST is replaced by vite-plugin-pwa.
precacheAndRoute(self.__WB_MANIFEST)
cleanupOutdatedCaches()
void sw.skipWaiting()
clientsClaim()
registerRoute(new NavigationRoute(createHandlerBoundToURL('/index.html')))
