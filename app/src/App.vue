<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { Bell, Check, ChevronRight, CircleHelp, Clock3, CloudOff, Eye, HeartPulse, Home, Languages, Settings, Smartphone, Video, WifiOff, X } from 'lucide-vue-next'
import type { AlertStatus, Incident, MonitoringStatus, Page } from './types'
import FeedPlayer from './components/FeedPlayer.vue'
import CowMark from './components/CowMark.vue'
import CowHealth from './components/CowHealth.vue'

const page = ref<Page>('home')
const farmName = ref('')
const alerts = ref<Incident[]>([])
const detectedCowCount = ref(0)
const separated = ref(0)
const connected = ref(false)
const reconnecting = ref(false)
const hasCameraUpdate = ref(false)
const notifications = ref(localStorage.getItem('pasishte.notifications') !== 'false')
const resolvedNotifications = ref(localStorage.getItem('pasishte.resolvedNotifications') === 'true')
const modal = ref(false)
const selected = ref<Incident | null>(null)
const latest = ref(0)
const toast = ref('')
const installPrompt = ref<any>(null)
const installing = ref(false)
const cameraName = ref('Камера')
const displayedCameraName = computed(() => /тест|test/i.test(cameraName.value) ? 'Пренос во живо' : cameraName.value)
const cameraUrl = ref('')
const backendUrl = (import.meta.env.VITE_BACKEND_URL || 'http://127.0.0.1:8000').replace(/\/+$/, '')
const backendReachable = ref(false)
const annotatedFeed = computed(() => cameraUrl.value.includes('/api/v1/current-frame.jpg'))
let toastTimer = 0
let backendPollTimer: number | undefined
let backendPollInProgress = false
let knownIncidentStatuses = new Map<string, AlertStatus>()

const activeAlerts = computed(() => alerts.value.filter(a => a.status !== 'RESOLVED'))
const resolvedAlerts = computed(() => alerts.value.filter(a => a.status === 'RESOLVED'))
const unread = computed(() => activeAlerts.value.filter(a => !a.seen).length)
const insideHerdCount = computed(() => Math.max(0, detectedCowCount.value - separated.value))
const displayedHerdCount = computed(() => hasCameraUpdate.value ? insideHerdCount.value : '—')
const displayedSeparated = computed(() => hasCameraUpdate.value ? separated.value : '—')
const currentStatus = computed<MonitoringStatus>(() => !hasCameraUpdate.value ? 'waiting' : !connected.value ? 'offline' : separated.value > 1 ? 'multiple' : separated.value === 1 ? 'attention' : 'normal')
const statusText = computed(() => ({ normal: 'Сите крави се заедно', attention: 'Една крава има потреба од внимание', multiple: 'Повеќе крави имаат потреба од внимание', offline: 'Следењето е прекинато', waiting: 'Се чека поврзување со камерата' })[currentStatus.value])
const statusIcon = computed(() => currentStatus.value === 'offline' ? WifiOff : currentStatus.value === 'normal' ? Check : Bell)
const lastUpdated = computed(() => latest.value ? new Intl.DateTimeFormat('mk-MK', { hour: '2-digit', minute: '2-digit' }).format(latest.value) : 'нема податоци')

function notify(message: string) {
  toast.value = message
  window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => toast.value = '', 3000)
}
function go(next: Page) { page.value = next; selected.value = null; window.scrollTo({ top: 0, behavior: 'smooth' }) }
async function markSeen(a: Incident) {
  try {
    const response = await fetch(`${backendUrl}/api/v1/incidents/${encodeURIComponent(a.id)}/acknowledge`, { method: 'POST' })
    if (!response.ok) throw new Error('Не може да се зачува.')
    a.seen = true
    if (a.status === 'CONFIRMED' || a.status === 'DETECTED') a.status = 'ACKNOWLEDGED'
    notify('Известувањето е означено како видено.')
  } catch { notify('Не може да се зачува. Проверете ја интернет-врската.') }
}
function openIncident(a: Incident) { go('alerts'); selected.value = a }
async function askNotifications() {
  if (!('Notification' in window)) { notify('Овој прелистувач не поддржува известувања.'); return }
  const permission = await Notification.requestPermission()
  notifications.value = permission === 'granted'
  localStorage.setItem('pasishte.notifications', String(notifications.value))
  notify(notifications.value ? 'Известувањата се вклучени на овој уред.' : 'Известувањата не се дозволени.')
}
async function preferenceChanged(which: 'enabled' | 'resolved') {
  if (which === 'enabled' && !notifications.value) { await askNotifications(); return }
  if (which === 'enabled') notifications.value = !notifications.value
  else resolvedNotifications.value = !resolvedNotifications.value
  localStorage.setItem('pasishte.notifications', String(notifications.value))
  localStorage.setItem('pasishte.resolvedNotifications', String(resolvedNotifications.value))
}
async function installApp() {
  if (installPrompt.value) { installing.value = true; await installPrompt.value.prompt(); installPrompt.value = null; installing.value = false }
  else notify(/iphone|ipad|ipod/i.test(navigator.userAgent) ? 'За инсталација: допрете „Сподели“, па „Додај на почетен екран“.' : 'Апликацијата може да се додаде од менито на прелистувачот „Инсталирај апликација“.')
}
function statusLabel(status: AlertStatus) { return ({ DETECTED: 'Забележан настан', CONFIRMED: 'Потврден аларм', ACKNOWLEDGED: 'Видено', RESOLVED: 'Разрешен' })[status] }
function fmt(date: number) { return new Intl.DateTimeFormat('mk-MK', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }).format(date) }
function onInstall(e: Event) { e.preventDefault(); installPrompt.value = e }
async function refreshBackend() {
  if (backendPollInProgress) return
  backendPollInProgress = true
  try {
    const response = await fetch(`${backendUrl}/api/v1/status`, { cache: 'no-store' })
    if (!response.ok) throw new Error('Backend недостапен')
    const data = await response.json() as {
      serviceStatus?: string; monitoringStatus?: string; detectedCowCount?: number; separatedCowCount?: number
      lastUpdated?: number; incidents?: Array<Record<string, unknown>>
    }
    backendReachable.value = true
    const timestamp = Number(data.lastUpdated) || 0
    const fresh = timestamp > 0 && Date.now() - timestamp < 90_000
    connected.value = data.serviceStatus === 'running' && data.monitoringStatus === 'ONLINE' && fresh
    reconnecting.value = data.serviceStatus === 'running' && !fresh
    detectedCowCount.value = Number(data.detectedCowCount) || 0
    separated.value = Number(data.separatedCowCount) || 0
    latest.value = timestamp
    hasCameraUpdate.value = timestamp > 0
    const nextAlerts = (Array.isArray(data.incidents) ? data.incidents : []).map(item => ({
      id: String(item.id || ''), title: String(item.title || 'Крава се одвои од стадото'),
      farm: farmName.value, camera: cameraName.value, trackingId: String(item.trackingId || '—'),
      status: String(item.status || 'CONFIRMED') as AlertStatus,
      detectedAt: Number(item.detectedAt) || Date.now(), durationMinutes: Number(item.durationMinutes) || 0,
      description: String(item.description || ''), seen: Boolean(item.acknowledgedAt),
    }))
    const newIncident = nextAlerts.find(item => item.status !== 'RESOLVED' && !knownIncidentStatuses.has(item.id))
    const returnedIncident = nextAlerts.find(item => item.status === 'RESOLVED' && knownIncidentStatuses.get(item.id) !== undefined && knownIncidentStatuses.get(item.id) !== 'RESOLVED')
    alerts.value = nextAlerts
    knownIncidentStatuses = new Map(nextAlerts.map(item => [item.id, item.status]))
    if (newIncident) {
      notify(newIncident.title)
      if (notifications.value && 'Notification' in window && Notification.permission === 'granted') {
        new Notification(newIncident.title, { body: newIncident.description || 'Една крава се оддалечи од стадото.' })
      }
    }
    if (returnedIncident && resolvedNotifications.value && 'Notification' in window && Notification.permission === 'granted') {
      new Notification('Кравата се врати кај стадото', { body: returnedIncident.description })
    }
  } catch {
    backendReachable.value = false
    connected.value = false
    reconnecting.value = false
  } finally { backendPollInProgress = false }
}
onMounted(() => {
  window.addEventListener('beforeinstallprompt', onInstall)
  farmName.value = 'Пасиште'
  cameraName.value = 'Пренос во живо'
  cameraUrl.value = `${backendUrl}/api/v1/current-frame.jpg`
  const incidentId = new URLSearchParams(window.location.search).get('incident')
  if (incidentId) page.value = 'alerts'
  void refreshBackend()
  backendPollTimer = window.setInterval(() => void refreshBackend(), 1000)
})
onUnmounted(() => { window.removeEventListener('beforeinstallprompt', onInstall); if (backendPollTimer) clearInterval(backendPollTimer); clearTimeout(toastTimer) })
</script>

<template>
  <div class="app-shell">
    <header class="topbar">
      <a class="brand" href="#home" @click.prevent="go('home')"><span class="brand-mark"><CowMark /></span><span>Пасиште<small>СЛЕДЕЊЕ НА СТАДОТО</small></span></a>
      <div class="header-right"><button class="icon-button" aria-label="Известувања" @click="go('alerts')"><Bell :size="21"/><b v-if="unread" class="badge">{{ unread }}</b></button></div>
    </header>

    <main class="main-content">
      <template v-if="page === 'home'">
        <div class="welcome"><div><p class="eyebrow">ДОБРО ДОЈДОВТЕ</p><h1>{{ farmName }}</h1><p class="muted">Еве што се случува со вашето стадо.</p></div></div>
        <section class="status-card" :class="currentStatus">
          <div class="status-symbol"><component :is="statusIcon" :size="29" :stroke-width="2.3"/></div>
          <div class="status-copy"><span class="eyebrow">СТАТУС НА СТАДОТО</span><h2>{{ statusText }}</h2><p>{{ hasCameraUpdate ? `Последно следење: ${lastUpdated}` : 'Се чекаат податоци од преносот' }}</p></div>
        </section>
        <div class="metric-row">
          <article class="metric-card"><div class="metric-icon green"><Eye :size="20"/></div><span>Во стадото</span><strong>{{ displayedHerdCount }}</strong><small>{{ connected ? 'Крави во главното стадо' : hasCameraUpdate ? `Последен податок: ${lastUpdated}` : 'Нема податоци' }}</small></article>
          <article class="metric-card"><div class="metric-icon" :class="separated ? 'amber' : 'sage'"><Bell :size="20"/></div><span>Надвор од стадото</span><strong :class="separated ? 'text-amber' : ''">{{ displayedSeparated }}</strong><small>{{ connected ? (separated ? 'Потребна е проверка' : 'Сите крави се во стадото') : hasCameraUpdate ? `Последен податок: ${lastUpdated}` : 'Нема податоци' }}</small></article>
        </div>
        <button class="primary-button live-cta" @click="go('live')"><Video :size="21"/> Прегледај во живо <ChevronRight :size="20" class="push-right"/></button>
        <section v-if="activeAlerts.length" class="recent-alert card"><div class="section-head"><h2>Потребно е внимание</h2><span class="pill critical">АКТИВЕН АЛАРМ</span></div><div class="recent-body"><div class="cow-avatar">🐄</div><div><h3>{{ activeAlerts[0].title }}</h3><p>{{ activeAlerts[0].trackingId }} <span class="dot-sep">·</span> {{ fmt(activeAlerts[0].detectedAt) }}</p></div></div><button class="outline-button" @click="openIncident(activeAlerts[0])">Погледни го алармот <ChevronRight :size="18"/></button></section>
         <section v-else class="calm-note"><div class="calm-icon"><component :is="connected ? Check : CloudOff" :size="19"/></div><div><strong>{{ connected ? 'Сè е во ред' : hasCameraUpdate ? 'Нема активни аларми' : 'Нема свежи податоци' }}</strong><p>{{ connected ? 'Нема крави одвоени од стадото.' : 'Мониторингот не е достапен, па состојбата не може да се потврди.' }}</p></div></section>
      </template>

      <template v-else-if="page === 'live'">
        <div class="page-heading"><div><p class="eyebrow">{{ displayedCameraName.toLocaleUpperCase('mk-MK') }}</p><h1>Пренос во живо</h1></div></div>
        <FeedPlayer :url="cameraUrl" :feed-connected="backendReachable" :reconnecting="reconnecting" :refresh-interval-ms="annotatedFeed ? 500 : 4000" :timestamp="lastUpdated" />
        <div class="metric-row compact"><article class="metric-card"><span>Во стадото</span><strong>{{ displayedHerdCount }}</strong></article><article class="metric-card"><span>Надвор од стадото</span><strong :class="separated ? 'text-amber' : ''">{{ displayedSeparated }}</strong></article></div>
      </template>

      <template v-else-if="page === 'health'">
        <CowHealth />
      </template>

      <template v-else-if="page === 'alerts'">
        <div class="page-heading"><div><p class="eyebrow">ИЗВЕСТУВАЊА</p><h1>Аларми</h1></div><span v-if="unread" class="unread-count">{{ unread }} нови</span></div>
        <section v-if="selected" class="selected-incident card"><button class="back-link" @click="selected = null">← Сите аларми</button><div class="section-head"><h2>{{ selected.title }}</h2><span class="pill" :class="selected.status === 'RESOLVED' ? 'resolved' : 'critical'">{{ statusLabel(selected.status) }}</span></div><p class="incident-time"><Clock3 :size="16"/> {{ fmt(selected.detectedAt) }}</p><div class="incident-tracking"><span>Временен број за следење</span><strong>{{ selected.trackingId }}</strong></div><dl><div><dt>Фарма</dt><dd>{{ selected.farm }}</dd></div><div><dt>Камера</dt><dd>{{ selected.camera }}</dd></div><div><dt>Одвоена</dt><dd>{{ selected.durationMinutes }} минути</dd></div></dl><p class="incident-description">{{ selected.description }}</p><button class="primary-button" @click="go('live')"><Video :size="19"/> Прегледај во живо</button><button v-if="selected.status !== 'RESOLVED' && !selected.seen" class="outline-button full" @click="markSeen(selected!)"><Check :size="18"/> Означи како видено</button><div v-else-if="selected.status === 'RESOLVED'" class="resolved-note"><Check :size="17"/> Овој аларм е разрешен</div><div v-else class="resolved-note"><Check :size="17"/> Алармот е виден и останува активен додека кравата не се врати.</div></section>
        <template v-else>
          <section class="alert-section"><div class="section-head"><h2>Активни аларми</h2><span class="count-bubble">{{ activeAlerts.length }}</span></div><div v-if="!activeAlerts.length" class="empty-state card"><div class="calm-icon"><Check :size="21"/></div><strong>Нема активни аларми</strong><p>Ако крава се одвои од стадото, ќе се појави известување тука.</p></div><article v-for="a in activeAlerts" :key="a.id" class="alert-card card" @click="selected = a"><div class="alert-card-top"><span class="pill critical">{{ statusLabel(a.status) }}</span><span v-if="!a.seen" class="new-dot">Ново</span></div><h3>{{ a.title }}</h3><p>{{ a.farm }} <span class="dot-sep">·</span> {{ fmt(a.detectedAt) }}</p><div class="alert-meta"><span>🐄 {{ a.trackingId }}</span><span>{{ a.durationMinutes }} мин. одвоена</span></div><div class="alert-actions"><button class="outline-button" @click.stop="go('live')"><Video :size="17"/> Преглед во живо</button><button v-if="!a.seen" class="text-button" @click.stop="markSeen(a)"><Check :size="16"/> Видено</button><span v-else class="seen-label"><Check :size="15"/> Видено</span></div></article></section>
          <section class="alert-section resolved-section"><div class="section-head"><h2>Разрешени аларми</h2><span class="count-bubble neutral">{{ resolvedAlerts.length }}</span></div><div v-if="!resolvedAlerts.length" class="empty-state small-empty"><p>Тука ќе се појават алармите кога кравите ќе се вратат.</p></div><article v-for="a in resolvedAlerts" :key="a.id" class="resolved-card card" @click="selected = a"><div><strong>{{ a.title }}</strong><p>{{ fmt(a.detectedAt) }} · {{ a.trackingId }}</p></div><span class="pill resolved">Разрешен</span><ChevronRight :size="18"/></article></section>
        </template>
      </template>

      <template v-else>
        <div class="page-heading"><div><p class="eyebrow">ПРИЛАГОДИ ЈА АПЛИКАЦИЈАТА</p><h1>Поставки</h1></div><Settings :size="27" class="heading-icon"/></div>
        <section class="settings-group"><h2>Известувања</h2><button class="setting-row setting-button" role="switch" :aria-checked="notifications" @click="preferenceChanged('enabled')"><div class="setting-icon"><Bell :size="19"/></div><span class="setting-main">Известувања на уредот<small>Додека апликацијата е отворена</small></span><span class="toggle" :class="{ on: notifications }"><i/></span></button><button class="setting-row setting-button" role="switch" :aria-checked="resolvedNotifications" @click="preferenceChanged('resolved')"><div class="setting-icon"><Check :size="19"/></div><span class="setting-main">Кога кравата ќе се врати<small>Известување за разрешен аларм</small></span><span class="toggle" :class="{ on: resolvedNotifications }"><i/></span></button></section>
        <section class="settings-group"><h2>Изглед</h2><div class="setting-row"><div class="setting-icon"><Eye :size="19"/></div><span class="setting-main">Ознаки на камерата<small>Рамките околу забележаните крави се секогаш прикажани</small></span><Check :size="19" class="heading-icon"/></div><div class="setting-row"><div class="setting-icon"><Languages :size="19"/></div><span class="setting-main">Јазик<small>Јазик на апликацијата</small></span><span class="language-value">Македонски <ChevronRight :size="17"/></span></div></section>
        <section class="settings-group"><h2>Апликација и помош</h2><button class="setting-row setting-button" @click="installApp"><div class="setting-icon"><Smartphone :size="19"/></div><span class="setting-main">Додај на почетен екран<small>Користи Пасиште како апликација</small></span><span class="language-value">{{ installing ? 'Се отвора…' : 'Отвори' }} <ChevronRight :size="17"/></span></button><button class="setting-row setting-button" @click="modal = true"><div class="setting-icon"><CircleHelp :size="19"/></div><span class="setting-main">Помош и поддршка<small>Како да го користите Пасиште</small></span><ChevronRight :size="18"/></button></section>
        <div class="settings-footer"></div>
      </template>
    </main>

    <nav class="bottom-nav" aria-label="Главна навигација"><button :class="{ active: page === 'home' }" @click="go('home')"><Home/><span>Дома</span></button><button :class="{ active: page === 'live' }" @click="go('live')"><Video/><span>Камера</span></button><button :class="{ active: page === 'health' }" @click="go('health')"><HeartPulse/><span>Здравје</span></button><button :class="{ active: page === 'alerts' }" @click="go('alerts')"><span class="nav-icon"><Bell/><b v-if="unread" class="badge nav-badge">{{ unread }}</b></span><span>Аларми</span></button><button :class="{ active: page === 'settings' }" @click="go('settings')"><Settings/><span>Поставки</span></button></nav>
    <Transition><div v-if="toast" class="toast" role="status">{{ toast }}<button aria-label="Затвори" @click="toast = ''"><X :size="17"/></button></div></Transition>
    <div v-if="modal" class="modal-scrim" @click.self="modal = false"><section class="help-modal card"><button class="modal-close" aria-label="Затвори" @click="modal = false"><X/></button><div class="help-mark"><CircleHelp :size="25"/></div><h2>Тука сме да помогнем</h2><p>Пасиште ви известува кога кравите ќе се оддалечат од стадото.</p><ol><li>На почетниот екран проверете го статусот на стадото.</li><li>Во „Камера“ прегледајте го пасиштето.</li><li>Во „Аларми“ означете дека сте го виделе известувањето.</li></ol><p class="help-foot">За поддршка, обратете се кај администраторот на вашата фарма.</p><button class="primary-button" @click="modal = false">Разбирам</button></section></div>
  </div>
</template>
