/// <reference lib="webworker" />
import { cleanupOutdatedCaches, createHandlerBoundToURL, precacheAndRoute } from 'workbox-precaching'
import { clientsClaim } from 'workbox-core'
import { NavigationRoute, registerRoute } from 'workbox-routing'
import { initializeApp } from 'firebase/app'
import { getMessaging, onBackgroundMessage } from 'firebase/messaging/sw'

declare const __FIREBASE_CONFIG__: Record<string, string>
const sw = globalThis as unknown as ServiceWorkerGlobalScope

// Workbox injects this placeholder during the production PWA build.
// @ts-expect-error __WB_MANIFEST is replaced by vite-plugin-pwa.
precacheAndRoute(self.__WB_MANIFEST)
cleanupOutdatedCaches()
void sw.skipWaiting()
clientsClaim()
registerRoute(new NavigationRoute(createHandlerBoundToURL('/index.html')))

if (__FIREBASE_CONFIG__.apiKey && __FIREBASE_CONFIG__.projectId && __FIREBASE_CONFIG__.appId) {
  const app = initializeApp(__FIREBASE_CONFIG__)
  const messaging = getMessaging(app)
  onBackgroundMessage(messaging, payload => {
    // FCM displays notification payloads automatically. For data-only messages, show a local notification.
    if (!payload.notification) {
      const title = String(payload.data?.title || 'На кравата ѝ треба внимание')
      const incidentId = String(payload.data?.incidentId || '')
      void sw.registration.showNotification(title, {
        body: String(payload.data?.body || 'Една крава се оддалечи од главното стадо.'),
        icon: '/icons/icon.svg', tag: incidentId || 'herdwatch-alert',
        data: { url: incidentId ? `/?incident=${incidentId}` : '/' },
      })
    }
  })
}

sw.addEventListener('notificationclick', event => {
  event.notification.close()
  const path = (event.notification.data as { url?: string } | undefined)?.url || '/'
  event.waitUntil(sw.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(clients => {
    const existing = clients.find(client => 'focus' in client) as WindowClient | undefined
    return existing ? existing.navigate(path).then(client => client?.focus()) : sw.clients.openWindow(path)
  }))
})
