<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { Bell, Camera, Check, ChevronRight, CircleHelp, Clock3, CloudOff, Eye, Home, Languages, LogOut, Play, Settings, Shield, Signal, Smartphone, Video, Wifi, WifiOff, X } from 'lucide-vue-next'
import type { AlertStatus, DetectionBox, Incident, MonitoringStatus, Page } from './types'
import FeedPlayer from './components/FeedPlayer.vue'
import { firebaseConfigured, authErrorMessage, onUser, login as firebaseLogin, logout as firebaseLogout, resetPassword as firebaseResetPassword, listenFarm, listenPreferences, registerPushToken, firebaseTestNotification, saveNotificationPreferences, saveFarmSettings, acknowledgeRemoteIncident } from './firebase'

const page = ref<Page>('home')
const farmName = ref(firebaseConfigured ? 'Моја фарма' : (localStorage.getItem('hw-farm') || 'Фарма Зелени Рид'))
const alerts = ref<Incident[]>(firebaseConfigured ? [] : (JSON.parse(localStorage.getItem('hw-alerts') || 'null') || []))
const separated = ref(0)
const cows = ref(24)
const demoDetections: DetectionBox[] = [
  { trackingId: 'Т-241', x: 0.14, y: 0.52, width: 0.105, height: 0.16, separated: false },
  { trackingId: 'Т-243', x: 0.32, y: 0.65, width: 0.1, height: 0.14, separated: false },
  { trackingId: 'Т-244', x: 0.48, y: 0.51, width: 0.11, height: 0.17, separated: false },
  { trackingId: 'Т-246', x: 0.63, y: 0.68, width: 0.09, height: 0.13, separated: false },
  { trackingId: 'Т-247', x: 0.76, y: 0.5, width: 0.11, height: 0.17, separated: false },
]
const detections = ref<DetectionBox[]>(firebaseConfigured ? [] : demoDetections.map(box => ({ ...box })))
const connected = ref(!firebaseConfigured)
const reconnecting = ref(false)
const demo = ref(!firebaseConfigured)
const firebaseDemoFarm = ref(false)
const showControls = ref(false)
const overlay = ref(true)
const notifications = ref(true)
const resolvedNotifications = ref(false)
const modal = ref(false)
const selected = ref<Incident | null>(null)
const streamMode = ref<'demo' | 'camera'>('demo')
const latest = ref(Date.now())
const hasCameraUpdate = ref(!firebaseConfigured)
const toast = ref('')
const installPrompt = ref<any>(null)
const installing = ref(false)
const farmId = ref('')
const cameraId = ref('demo-camera-01')
const cameraName = ref('Камера кај пасиштето')
const cameraUrl = ref('')
const annotatedCameraUrl = ref('')
const expectedHerdSize = ref(24)
const isAdmin = ref(false)
const user = ref<{ uid: string; email?: string | null } | null>(null)
const demoSignedIn = ref(!firebaseConfigured && localStorage.getItem('hw-demo-session') === 'true')
const email = ref('')
const password = ref('')
const loginError = ref('')
const busy = ref(false)
const demoFeedUrl = import.meta.env.VITE_DEMO_VIDEO_URL || ''
const activeFeedUrl = computed(() => streamMode.value === 'demo' ? demoFeedUrl : (overlay.value && annotatedCameraUrl.value ? annotatedCameraUrl.value : cameraUrl.value))
const allowDetections = computed(() => demo.value ? streamMode.value === 'demo' : (streamMode.value === 'camera' && !!cameraUrl.value))
const loginRequired = computed(() => firebaseConfigured ? !user.value : !demoSignedIn.value)
let toastTimer = 0
let heartbeat: number | undefined
let stopAuth: (() => void) | undefined
let stopFarm: (() => void) | undefined
let stopPreferences: (() => void) | undefined

const activeAlerts = computed(() => alerts.value.filter(a => a.status !== 'RESOLVED'))
const resolvedAlerts = computed(() => alerts.value.filter(a => a.status === 'RESOLVED'))
const unread = computed(() => activeAlerts.value.filter(a => !a.seen).length)
const displayedCows = computed(() => hasCameraUpdate.value ? cows.value : '—')
const displayedSeparated = computed(() => hasCameraUpdate.value ? separated.value : '—')
const currentStatus = computed<MonitoringStatus>(() => !connected.value ? (hasCameraUpdate.value ? 'offline' : 'waiting') : separated.value > 1 ? 'multiple' : separated.value === 1 ? 'attention' : 'normal')
const statusText = computed(() => ({ normal: 'Сите крави се заедно', attention: 'Една крава има потреба од внимание', multiple: 'Повеќе крави имаат потреба од внимание', offline: 'Следењето е прекинато', waiting: 'Се чека поврзување со камерата' })[currentStatus.value])
const statusIcon = computed(() => currentStatus.value === 'offline' ? WifiOff : currentStatus.value === 'normal' ? Check : Bell)
const lastUpdated = computed(() => latest.value ? new Intl.DateTimeFormat('mk-MK', { hour: '2-digit', minute: '2-digit' }).format(latest.value) : 'нема податоци')

watch([alerts, farmName], () => {
  localStorage.setItem('hw-alerts', JSON.stringify(alerts.value))
  localStorage.setItem('hw-farm', farmName.value)
}, { deep: true })

function notify(message: string) {
  toast.value = message
  window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => toast.value = '', 3000)
}
function go(next: Page) { page.value = next; selected.value = null; window.scrollTo({ top: 0, behavior: 'smooth' }) }
function newIncident(): Incident {
  const now = Date.now()
  const n = alerts.value.filter(a => a.status !== 'RESOLVED').length + 1
  return { id: `demo-${now}`, title: n > 1 ? 'Крави се одвоија од стадото' : 'Крава се одвои од стадото', farm: farmName.value, camera: 'Камера кај пасиштето', trackingId: `Т-${String(100 + Math.floor(Math.random() * 899))}`, status: 'CONFIRMED', detectedAt: now, durationMinutes: 2, description: 'Камерата забележа дека кравата се движи подалеку од главното стадо. Проверете го преносот во живо.', seen: false }
}
function simulate(kind: 'one' | 'many' | 'return' | 'disconnect' | 'reconnect' | 'normal') {
  latest.value = Date.now()
  if (kind === 'one' || kind === 'many') {
    const count = kind === 'one' ? 1 : 3
    separated.value = count
    detections.value = demoDetections.map((box, index) => ({ ...box, separated: count === 1 ? index === 4 : index >= 2 }))
    const existing = activeAlerts.value[0]
    if (existing) { existing.durationMinutes += 2; existing.title = count > 1 ? 'Повеќе крави се одвоија од стадото' : 'Крава се одвои од стадото' }
    else alerts.value.unshift(newIncident())
    notify(count > 1 ? 'Активиран е демо-аларм: 3 крави се одвоени.' : 'Активиран е демо-аларм: 1 крава е одвоена.')
    if (!firebaseConfigured && notifications.value && 'Notification' in window && Notification.permission === 'granted') new Notification('На кравата ѝ треба внимание', { body: 'Една крава се оддалечи од главното стадо.', tag: 'herdwatch-demo', icon: '/icons/icon.svg' })
  } else if (kind === 'return') {
    separated.value = 0
    detections.value = demoDetections.map(box => ({ ...box, separated: false }))
    activeAlerts.value.forEach(a => { a.status = 'RESOLVED'; a.seen = true })
    notify('Демо-настан: кравите се вратија кај стадото.')
  } else if (kind === 'disconnect') { connected.value = false; notify('Демо-настан: камерата е исклучена.') }
  else if (kind === 'reconnect') { connected.value = true; notify('Камерата повторно е поврзана.') }
  else { separated.value = 0; detections.value = demoDetections.map(box => ({ ...box, separated: false })); notify('Демо-настан: стадото пасе заедно.') }
}
async function markSeen(a: Incident) {
  try {
    if (firebaseConfigured && user.value) await acknowledgeRemoteIncident(a.id)
    a.seen = true
    if (a.status === 'CONFIRMED' || a.status === 'DETECTED') a.status = 'ACKNOWLEDGED'
    notify('Известувањето е означено како видено.')
  } catch { notify('Не може да се зачува. Проверете ја интернет-врската.') }
}
function openIncident(a: Incident) { go('alerts'); selected.value = a }
async function askNotifications() {
  if (firebaseConfigured && user.value) {
    try { await registerPushToken(user.value.uid); notifications.value = true; await saveNotificationPreferences(user.value.uid, true, resolvedNotifications.value); notify('Известувањата се вклучени на овој уред.') }
    catch (error) { notify(error instanceof Error ? error.message : 'Не може да се вклучат известувањата.') }
    return
  }
  if (!('Notification' in window)) { notify('Овој прелистувач не поддржува push-известувања.'); return }
  const permission = await Notification.requestPermission()
  notifications.value = permission === 'granted'
  notify(permission === 'granted' ? 'Известувањата се вклучени.' : 'Дозволата за известувања не е одобрена.')
}
async function preferenceChanged(which: 'enabled' | 'resolved') {
  if (which === 'enabled' && !notifications.value) { await askNotifications(); return }
  if (which === 'enabled') notifications.value = !notifications.value
  else resolvedNotifications.value = !resolvedNotifications.value
  if (firebaseConfigured && user.value) {
    try { await saveNotificationPreferences(user.value.uid, notifications.value, resolvedNotifications.value) }
    catch { notify('Поставката не може да се зачува. Проверете ја интернет-врската.') }
  }
}
async function submitLogin() {
  loginError.value = ''; busy.value = true
  try { await firebaseLogin(email.value, password.value) }
  catch (error) { loginError.value = authErrorMessage(error) }
  finally { busy.value = false }
}
function enterDemo() { demoSignedIn.value = true; localStorage.setItem('hw-demo-session', 'true'); notify('Отворен е локалниот демо-режим. Ова не е Firebase најава.') }
function exitDemo() { demoSignedIn.value = false; localStorage.removeItem('hw-demo-session'); page.value = 'home'; notify('Излеговте од демо-сесијата.') }
async function forgottenPassword() {
  if (!email.value.trim()) { loginError.value = 'Внесете ја вашата е-пошта за да ви испратиме линк.'; return }
  try { await firebaseResetPassword(email.value); loginError.value = 'Линкот за промена на лозинката е испратен на вашата е-пошта.' }
  catch (error) { loginError.value = authErrorMessage(error) }
}
async function sendTestPush() {
  if (firebaseConfigured && user.value) {
    try { await firebaseTestNotification(); notify('Тест-известувањето е испратено.') }
    catch (error) { notify(error instanceof Error ? error.message : 'Не може да се испрати тест-известување.') }
  } else await askNotifications()
}
async function saveAdminSettings() {
  if (!isAdmin.value || !farmId.value) return
  for (const url of [cameraUrl.value, annotatedCameraUrl.value]) {
    if (url) {
      try { if (new URL(url).protocol !== 'https:') throw new Error() }
      catch { notify('Адресата на камерата мора да биде HTTPS.'); return }
    }
  }
  try {
    await saveFarmSettings(farmId.value, cameraId.value, { farmName: farmName.value.trim(), expectedHerdSize: expectedHerdSize.value, cameraName: cameraName.value.trim(), streamUrl: cameraUrl.value.trim(), annotatedStreamUrl: annotatedCameraUrl.value.trim() })
    notify('Камерата и фармата се зачувани.')
  } catch { notify('Поставките не може да се зачуваат. Проверете ги администраторските права.') }
}
async function installApp() {
  if (installPrompt.value) { installing.value = true; await installPrompt.value.prompt(); installPrompt.value = null; installing.value = false }
  else notify(/iphone|ipad|ipod/i.test(navigator.userAgent) ? 'За инсталација: допрете „Сподели“, па „Додај на почетен екран“.' : 'Апликацијата може да се додаде од менито на прелистувачот „Инсталирај апликација“.')
}
function statusLabel(status: AlertStatus) { return ({ DETECTED: 'Забележан настан', CONFIRMED: 'Потврден аларм', ACKNOWLEDGED: 'Видено', RESOLVED: 'Разрешен' })[status] }
function fmt(date: number) { return new Intl.DateTimeFormat('mk-MK', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }).format(date) }
function onInstall(e: Event) { e.preventDefault(); installPrompt.value = e }
onMounted(() => {
  window.addEventListener('beforeinstallprompt', onInstall)
  if (firebaseConfigured) stopAuth = onUser(current => {
    stopFarm?.(); stopPreferences?.(); user.value = current
    if (!current) { firebaseDemoFarm.value = false; demo.value = false; connected.value = false; separated.value = 0; return }
    stopPreferences = listenPreferences(current.uid, (enabled, resolved) => { notifications.value = enabled; resolvedNotifications.value = resolved })
    stopFarm = listenFarm(current.uid, {
      farm: (name, id, role, herdSize, isDemo) => { farmName.value = name; alerts.value = alerts.value.map(item => ({ ...item, farm: name })); farmId.value = id; isAdmin.value = role === 'ADMINISTRATOR'; expectedHerdSize.value = herdSize || expectedHerdSize.value; firebaseDemoFarm.value = isDemo; demo.value = isDemo },
      camera: (id, name, stream, annotated) => { cameraId.value = id; cameraName.value = name; alerts.value = alerts.value.map(item => ({ ...item, camera: name })); cameraUrl.value = stream; annotatedCameraUrl.value = annotated; if (stream) streamMode.value = 'camera' },
      status: (count, apart, online, timestamp, isReconnecting, boxes) => { cows.value = count; separated.value = apart; connected.value = online; reconnecting.value = isReconnecting; latest.value = timestamp; hasCameraUpdate.value = timestamp > 0; detections.value = boxes; demo.value = firebaseDemoFarm.value },
      incidents: items => {
        alerts.value = items.map(item => ({ ...item, farm: farmName.value, camera: cameraName.value })); demo.value = firebaseDemoFarm.value
        const incidentId = new URLSearchParams(window.location.search).get('incident')
        const deepLinked = incidentId ? items.find(item => item.id === incidentId) : undefined
        if (deepLinked) { page.value = 'alerts'; selected.value = deepLinked }
      },
      error: error => { notify(error.message); connected.value = false },
    })
  })
  heartbeat = window.setInterval(() => { if (connected.value && demo.value) latest.value = Date.now() }, 15000)
})
onUnmounted(() => { window.removeEventListener('beforeinstallprompt', onInstall); stopFarm?.(); stopPreferences?.(); stopAuth?.(); if (heartbeat) clearInterval(heartbeat); clearTimeout(toastTimer) })
</script>

<template>
  <div class="app-shell">
    <header class="topbar">
      <a class="brand" href="#home" @click.prevent="go('home')"><span class="brand-mark"><Shield :size="23" stroke-width="2.4" /></span><span>Пасиште<small>СЛЕДЕЊЕ НА СТАДОТО</small></span></a>
      <div class="header-right"><span v-if="demo" class="demo-pill"><span></span> ДЕМО</span><span v-else class="connection-pill online"><i/> ПОВРЗАНО</span><button class="icon-button" aria-label="Известувања" @click="go('alerts')"><Bell :size="21"/><b v-if="unread" class="badge">{{ unread }}</b></button></div>
    </header>

    <main class="main-content">
      <section v-if="loginRequired" class="login-card card">
        <div class="login-logo"><Shield :size="30"/></div><p class="eyebrow">ПАСИШТЕ</p><h1>{{ firebaseConfigured ? 'Најавете се' : 'Влез во демо-режим' }}</h1>
        <template v-if="firebaseConfigured"><p class="login-intro">Внесете ја е-поштата и лозинката што ви ги даде администраторот на фармата.</p><form @submit.prevent="submitLogin"><label for="loginEmail">Е-пошта</label><input id="loginEmail" v-model="email" type="email" autocomplete="username" required placeholder="vas@farma.mk"/><label for="loginPassword">Лозинка</label><input id="loginPassword" v-model="password" type="password" autocomplete="current-password" required placeholder="Вашата лозинка"/><p v-if="loginError" class="login-error" role="status">{{ loginError }}</p><button class="primary-button" type="submit" :disabled="busy">{{ busy ? 'Се најавуваме…' : 'Најави се' }}</button></form><button class="text-button reset-link" @click="forgottenPassword">Ја заборавив лозинката</button></template>
        <template v-else><p class="demo-login-note"><strong>Firebase не е поврзан.</strong> Продолжете со пример-податоци за да го испробате интерфејсот. Оваа локална демо-сесија не проверува лозинка и не штити вистинска сметка.</p><button class="primary-button" @click="enterDemo">Продолжи како демо-корисник</button></template>
      </section>
      <template v-else>
      <template v-if="page === 'home'">
        <div class="welcome"><div><p class="eyebrow">ДОБРО ДОЈДОВТЕ</p><h1>{{ farmName }}</h1><p class="muted">Еве што се случува со вашето стадо.</p></div><div class="weather-mark">🌿</div></div>
        <section class="status-card" :class="currentStatus">
          <div class="status-symbol"><component :is="statusIcon" :size="29" :stroke-width="2.3"/></div>
          <div class="status-copy"><span class="eyebrow">СТАТУС НА СТАДОТО</span><h2>{{ statusText }}</h2><p><component :is="connected ? Signal : CloudOff" :size="15"/> {{ connected ? 'Камерата е поврзана' : reconnecting ? 'Камерата повторно се поврзува' : 'Камерата е исклучена' }} <span class="dot-sep">·</span> Проверено во {{ lastUpdated }}</p></div>
        </section>
        <div class="metric-row">
          <article class="metric-card"><div class="metric-icon green"><Eye :size="20"/></div><span>{{ connected ? 'Забележани крави' : 'Последно забележани' }}</span><strong>{{ displayedCows }}</strong><small>{{ connected ? (expectedHerdSize ? `од ${expectedHerdSize} очекувани` : 'Податоци во живо') : (hasCameraUpdate ? 'Податоци од последната врска' : 'Нема свежи податоци') }}</small></article>
          <article class="metric-card"><div class="metric-icon" :class="separated ? 'amber' : 'sage'"><Bell :size="20"/></div><span>{{ connected ? 'Одвоени крави' : 'Последно одвоени' }}</span><strong :class="separated ? 'text-amber' : ''">{{ displayedSeparated }}</strong><small>{{ !hasCameraUpdate ? 'Нема свежи податоци' : separated ? 'Потребна е проверка' : (connected ? 'Нема одвоени крави' : 'Податоци од последната врска') }}</small></article>
        </div>
        <button class="primary-button live-cta" @click="go('live')"><Video :size="21"/> Прегледај во живо <ChevronRight :size="20" class="push-right"/></button>
        <section v-if="activeAlerts.length" class="recent-alert card"><div class="section-head"><h2>Потребно е внимание</h2><span class="pill critical">АКТИВЕН АЛАРМ</span></div><div class="recent-body"><div class="cow-avatar">🐄</div><div><h3>{{ activeAlerts[0].title }}</h3><p>{{ activeAlerts[0].trackingId }} <span class="dot-sep">·</span> {{ fmt(activeAlerts[0].detectedAt) }}</p></div></div><button class="outline-button" @click="openIncident(activeAlerts[0])">Погледни го алармот <ChevronRight :size="18"/></button></section>
        <section v-else class="calm-note"><div class="calm-icon"><Check :size="19"/></div><div><strong>Сè е во ред</strong><p>Ќе ве известиме ако некоја крава се одвои.</p></div></section>
        <div v-if="demo" class="demo-banner"><span class="demo-glyph">✦</span><div><strong>Режим за демонстрација</strong><p>Гледате пример-податоци. Нема вистинска камера или AI анализа.</p></div><button class="text-button" @click="showControls = !showControls">{{ showControls ? 'Сокриј' : 'Контроли' }}</button></div>
        <section v-if="showControls && demo" class="controls card"><h3>Симулирај настан</h3><div class="control-grid"><button @click="simulate('normal')"><Check :size="17"/> Нормално пасење</button><button @click="simulate('one')"><Bell :size="17"/> Една крава се одвои</button><button @click="simulate('many')"><Bell :size="17"/> Повеќе крави се одвоија</button><button @click="simulate('return')"><Check :size="17"/> Кравата се врати</button><button @click="simulate('disconnect')"><WifiOff :size="17"/> Исклучи камера</button><button @click="simulate('reconnect')"><Wifi :size="17"/> Поврзи камера</button><button @click="sendTestPush()"><Bell :size="17"/> Тест-известување</button></div></section>
      </template>

      <template v-else-if="page === 'live'">
        <div class="page-heading"><div><p class="eyebrow">{{ cameraName.toLocaleUpperCase('mk-MK') }}</p><h1>Пренос во живо</h1></div><span class="connection-pill" :class="connected ? 'online' : 'offline'"><i></i>{{ connected ? 'Поврзана' : reconnecting ? 'Се поврзува' : 'Исклучена' }}</span></div>
        <FeedPlayer :url="activeFeedUrl" :connected="connected" :reconnecting="reconnecting" :overlay="overlay" :detections="detections" :allow-detections="allowDetections" :annotated="streamMode === 'camera' && overlay && !!annotatedCameraUrl" :separated-count="separated" :tracking-id="activeAlerts[0]?.trackingId || 'Т-247'" :timestamp="lastUpdated" :demo="streamMode === 'demo' || !activeFeedUrl" />
        <div class="feed-switch"><button :class="streamMode === 'demo' ? 'selected' : ''" @click="streamMode = 'demo'"><Play :size="16"/> Демо-снимка</button><button :class="streamMode === 'camera' ? 'selected' : ''" @click="streamMode = 'camera'"><Camera :size="16"/> Камера</button></div>
        <div class="metric-row compact"><article class="metric-card"><span>{{ connected ? 'Забележани крави' : 'Последно забележани' }}</span><strong>{{ displayedCows }}</strong></article><article class="metric-card"><span>{{ connected ? 'Одвоени крави' : 'Последно одвоени' }}</span><strong :class="separated ? 'text-amber' : ''">{{ displayedSeparated }}</strong></article></div>
        <button class="overlay-toggle" role="switch" :aria-checked="overlay" @click="overlay = !overlay"><span class="toggle" :class="{ on: overlay }"><i/></span><span><strong>AI-ознаки</strong><small>Обоени рамки на кравите</small></span><span class="push-right">{{ overlay ? 'Вклучени' : 'Исклучени' }}</span></button>
        <p class="demo-disclaimer">Ова е демонстрација. Означувањата се симулирани, не се вистинска AI анализа.</p>
      </template>

      <template v-else-if="page === 'alerts'">
        <div class="page-heading"><div><p class="eyebrow">ИЗВЕСТУВАЊА</p><h1>Аларми</h1></div><span v-if="unread" class="unread-count">{{ unread }} нови</span></div>
        <section v-if="selected" class="selected-incident card"><button class="back-link" @click="selected = null">← Сите аларми</button><div class="section-head"><h2>{{ selected.title }}</h2><span class="pill" :class="selected.status === 'RESOLVED' ? 'resolved' : 'critical'">{{ statusLabel(selected.status) }}</span></div><p class="incident-time"><Clock3 :size="16"/> {{ fmt(selected.detectedAt) }}</p><div class="incident-art"><img v-if="selected.screenshot" :src="selected.screenshot" alt="Снимка од кравата во моментот на алармот"/><span v-else class="fallback-cow">🐄</span><span>{{ selected.trackingId }}</span></div><dl><div><dt>Фарма</dt><dd>{{ selected.farm }}</dd></div><div><dt>Камера</dt><dd>{{ selected.camera }}</dd></div><div><dt>Одвоена</dt><dd>{{ selected.durationMinutes }} минути</dd></div></dl><p class="incident-description">{{ selected.description }}</p><button class="primary-button" @click="go('live')"><Video :size="19"/> Прегледај во живо</button><button v-if="selected.status !== 'RESOLVED' && !selected.seen" class="outline-button full" @click="markSeen(selected!)"><Check :size="18"/> Означи како видено</button><div v-else-if="selected.status === 'RESOLVED'" class="resolved-note"><Check :size="17"/> Овој аларм е разрешен</div><div v-else class="resolved-note"><Check :size="17"/> Алармот е виден и останува активен додека кравата не се врати.</div></section>
        <template v-else>
          <section class="alert-section"><div class="section-head"><h2>Активни аларми</h2><span class="count-bubble">{{ activeAlerts.length }}</span></div><div v-if="!activeAlerts.length" class="empty-state card"><div class="calm-icon"><Check :size="21"/></div><strong>Нема активни аларми</strong><p>Ако крава се одвои од стадото, ќе се појави известување тука.</p></div><article v-for="a in activeAlerts" :key="a.id" class="alert-card card" @click="selected = a"><div class="alert-card-top"><span class="pill critical">{{ statusLabel(a.status) }}</span><span v-if="!a.seen" class="new-dot">Ново</span></div><h3>{{ a.title }}</h3><p>{{ a.farm }} <span class="dot-sep">·</span> {{ fmt(a.detectedAt) }}</p><div class="alert-meta"><span>🐄 {{ a.trackingId }}</span><span>{{ a.durationMinutes }} мин. одвоена</span></div><img v-if="a.screenshot" class="alert-thumb" :src="a.screenshot" alt="Снимка од кравата во моментот на алармот"/><div class="alert-actions"><button class="outline-button" @click.stop="go('live')"><Video :size="17"/> Преглед во живо</button><button v-if="!a.seen" class="text-button" @click.stop="markSeen(a)"><Check :size="16"/> Видено</button><span v-else class="seen-label"><Check :size="15"/> Видено</span></div></article></section>
          <section class="alert-section resolved-section"><div class="section-head"><h2>Разрешени аларми</h2><span class="count-bubble neutral">{{ resolvedAlerts.length }}</span></div><div v-if="!resolvedAlerts.length" class="empty-state small-empty"><p>Тука ќе се појават алармите кога кравите ќе се вратат.</p></div><article v-for="a in resolvedAlerts" :key="a.id" class="resolved-card card" @click="selected = a"><div><strong>{{ a.title }}</strong><p>{{ fmt(a.detectedAt) }} · {{ a.trackingId }}</p></div><span class="pill resolved">Разрешен</span><ChevronRight :size="18"/></article></section>
        </template>
      </template>

      <template v-else>
        <div class="page-heading"><div><p class="eyebrow">ПРИЛАГОДИ ЈА АПЛИКАЦИЈАТА</p><h1>Поставки</h1></div><Settings :size="27" class="heading-icon"/></div>
        <section class="settings-group"><h2>Вашата фарма</h2><div class="setting-row"><div class="setting-icon"><Home :size="19"/></div><label class="setting-main" for="farmName">Име на фарма<small>Името што се прикажува на почетниот екран</small></label><input id="farmName" v-model="farmName" class="farm-input" aria-label="Име на фарма" maxlength="40" :disabled="!demo && !isAdmin"/></div></section>
        <section class="settings-group"><h2>Известувања</h2><button class="setting-row setting-button" role="switch" :aria-checked="notifications" @click="preferenceChanged('enabled')"><div class="setting-icon"><Bell :size="19"/></div><span class="setting-main">Известувања на уредот<small>Кога кравите се одвоени</small></span><span class="toggle" :class="{ on: notifications }"><i/></span></button><button class="setting-row setting-button" role="switch" :aria-checked="resolvedNotifications" @click="preferenceChanged('resolved')"><div class="setting-icon"><Check :size="19"/></div><span class="setting-main">Кога кравата ќе се врати<small>Известување за разрешен аларм</small></span><span class="toggle" :class="{ on: resolvedNotifications }"><i/></span></button></section>
        <section class="settings-group"><h2>Изглед</h2><button class="setting-row setting-button" role="switch" :aria-checked="overlay" @click="overlay = !overlay"><div class="setting-icon"><Eye :size="19"/></div><span class="setting-main">AI-ознаки на камерата<small>Прикажи рамки околу забележаните крави</small></span><span class="toggle" :class="{ on: overlay }"><i/></span></button><div class="setting-row"><div class="setting-icon"><Languages :size="19"/></div><span class="setting-main">Јазик<small>Јазик на апликацијата</small></span><span class="language-value">Македонски <ChevronRight :size="17"/></span></div></section>
        <section class="settings-group"><h2>Апликација и помош</h2><button class="setting-row setting-button" @click="installApp"><div class="setting-icon"><Smartphone :size="19"/></div><span class="setting-main">Додај на почетен екран<small>Користи Пасиште како апликација</small></span><span class="language-value">{{ installing ? 'Се отвора…' : 'Отвори' }} <ChevronRight :size="17"/></span></button><button class="setting-row setting-button" @click="modal = true"><div class="setting-icon"><CircleHelp :size="19"/></div><span class="setting-main">Помош и поддршка<small>Како да го користите Пасиште</small></span><ChevronRight :size="18"/></button></section>
        <section v-if="isAdmin" class="settings-group admin-settings"><h2>Поставки за администратор</h2><div class="admin-card card"><label for="expectedSize">Очекуван број крави</label><input id="expectedSize" v-model.number="expectedHerdSize" type="number" min="1" max="10000"/><label for="cameraName">Име на камерата</label><input id="cameraName" v-model="cameraName" maxlength="60"/><label for="cameraUrl">HTTPS адреса на камерата</label><input id="cameraUrl" v-model="cameraUrl" type="url" placeholder="https://kamera.example/stream.mjpeg"/><small>Поддржува MJPEG, JPG/PNG endpoint или MP4. Адресите мора да бидат HTTPS.</small><label for="annotatedCameraUrl">Означен пренос (изборно)</label><input id="annotatedCameraUrl" v-model="annotatedCameraUrl" type="url" placeholder="https://kamera.example/annotated.mjpeg"/><button class="primary-button" @click="saveAdminSettings">Зачувај поставки</button></div></section>
        <div class="settings-footer"><span class="connection-pill" :class="connected ? 'online' : 'offline'"><i/>{{ demo ? 'Демо-режим' : (connected ? 'Следењето е активно' : 'Следењето не е достапно') }}</span><p v-if="demo">Приказ на пример-податоци. За вистинско следење потребно е поврзување со Firebase и камера.</p><button v-if="firebaseConfigured && user" class="logout-button" @click="firebaseLogout()"><LogOut :size="17"/> Одјави се</button><button v-else-if="!firebaseConfigured && demoSignedIn" class="logout-button" @click="exitDemo"><LogOut :size="17"/> Излези од демо</button></div>
      </template>
      </template>
    </main>

    <nav v-if="!loginRequired" class="bottom-nav" aria-label="Главна навигација"><button :class="{ active: page === 'home' }" @click="go('home')"><Home/><span>Дома</span></button><button :class="{ active: page === 'live' }" @click="go('live')"><Video/><span>Камера</span></button><button :class="{ active: page === 'alerts' }" @click="go('alerts')"><span class="nav-icon"><Bell/><b v-if="unread" class="badge nav-badge">{{ unread }}</b></span><span>Аларми</span></button><button :class="{ active: page === 'settings' }" @click="go('settings')"><Settings/><span>Поставки</span></button></nav>
    <Transition><div v-if="toast" class="toast" role="status">{{ toast }}<button aria-label="Затвори" @click="toast = ''"><X :size="17"/></button></div></Transition>
    <div v-if="modal" class="modal-scrim" @click.self="modal = false"><section class="help-modal card"><button class="modal-close" aria-label="Затвори" @click="modal = false"><X/></button><div class="help-mark"><CircleHelp :size="25"/></div><h2>Тука сме да помогнем</h2><p>Пасиште ви известува кога кравите ќе се оддалечат од стадото.</p><ol><li>На почетниот екран проверете го статусот на стадото.</li><li>Во „Камера“ прегледајте го пасиштето.</li><li>Во „Аларми“ означете дека сте го виделе известувањето.</li></ol><p class="help-foot">За поддршка, обратете се кај администраторот на вашата фарма.</p><button class="primary-button" @click="modal = false">Разбирам</button></section></div>
  </div>
</template>
