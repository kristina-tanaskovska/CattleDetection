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

sw.addEventListener('push', event => {
  const pushEvent = event as PushEvent
  let payload: { title?: string; body?: string; incidentId?: string } = {}
  try { payload = pushEvent.data?.json() || {} } catch { payload = { body: pushEvent.data?.text() } }
  const incidentId = String(payload.incidentId || '')
  pushEvent.waitUntil(sw.registration.showNotification(String(payload.title || 'На кравата ѝ треба внимание'), {
    body: String(payload.body || 'Една крава се оддалечи од главното стадо.'),
    icon: '/icons/icon-192.png', tag: incidentId || 'pasishte-alert',
    data: { url: incidentId ? `/?incident=${encodeURIComponent(incidentId)}` : '/' },
  }))
})

sw.addEventListener('notificationclick', event => {
  event.notification.close()
  const path = (event.notification.data as { url?: string } | undefined)?.url || '/'
  event.waitUntil(sw.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(clients => {
    const existing = clients.find(client => 'focus' in client) as WindowClient | undefined
    if (!existing) return sw.clients.openWindow(path)
    return existing.navigate(path).then(client => client?.focus())
  }))
})
