<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { Activity, AlertTriangle, Check, CircleHelp, HeartPulse, Pause, Play, RefreshCw } from 'lucide-vue-next'
import type { HealthCheckState, HealthTrack } from '../types'

interface HealthFrame {
  frameIndex: number
  time_seconds: number
  width: number
  height: number
}

const backendUrl = (import.meta.env.VITE_BACKEND_URL || 'http://127.0.0.1:8000').replace(/\/+$/, '')
const state = ref<HealthCheckState | null>(null)
const frames = ref<HealthFrame[]>([])
const framesReady = ref(false)
const currentFrameIndex = ref(0)
const videoMode = ref<'source' | 'analysis'>('source')
const sequencePlaying = ref(true)
const loading = ref(false)
const error = ref('')
const videoVersion = ref(0)
let pollTimer: number | undefined
let sequenceTimer: number | undefined

const tracks = computed(() => state.value?.report?.tracks || [])
const issueTracks = computed(() => tracks.value.filter(track => track.status === 'possible_mobility_issue'))
const evaluatedTracks = computed(() => tracks.value.filter(track => track.status !== 'insufficient_evidence'))
const currentFrame = computed(() => frames.value[currentFrameIndex.value])
const frameUrl = computed(() => currentFrame.value
  ? `${backendUrl}/api/v1/health-check/frames/${currentFrame.value.frameIndex}.jpg?v=${videoVersion.value}`
  : '')
const sourceVideoUrl = computed(() => `${backendUrl}/api/v1/health-check/source.mp4?v=${videoVersion.value}`)

function frameIntervalMs() {
  if (frames.value.length < 2) return 125
  return Math.max(30, (frames.value[1].time_seconds - frames.value[0].time_seconds) * 1000)
}
function stopSequence() {
  if (sequenceTimer) clearInterval(sequenceTimer)
  sequenceTimer = undefined
}
function startSequence() {
  stopSequence()
  if (frames.value.length < 2 || !sequencePlaying.value) return
  sequenceTimer = window.setInterval(() => {
    currentFrameIndex.value = (currentFrameIndex.value + 1) % frames.value.length
  }, frameIntervalMs())
}
function setVideoMode(mode: 'source' | 'analysis') {
  videoMode.value = mode
  if (mode === 'analysis') {
    sequencePlaying.value = true
    startSequence()
  } else stopSequence()
}
function toggleSequence() {
  sequencePlaying.value = !sequencePlaying.value
  if (sequencePlaying.value) startSequence()
  else stopSequence()
}

async function loadFrames() {
  const response = await fetch(`${backendUrl}/api/v1/health-check/frames`, { cache: 'no-store' })
  const data = await response.json()
  if (!response.ok) throw new Error(data.detail || 'Означените кадри не се достапни.')
  frames.value = Array.isArray(data.frames) ? data.frames as HealthFrame[] : []
  currentFrameIndex.value = 0
  videoVersion.value = Date.now()
  framesReady.value = false
  if (frames.value.length) {
    await Promise.all(frames.value.map(frame => new Promise<void>(resolve => {
      const image = new Image()
      image.onload = () => resolve()
      image.onerror = () => resolve()
      image.src = `${backendUrl}/api/v1/health-check/frames/${frame.frameIndex}.jpg?v=${videoVersion.value}`
    })))
    framesReady.value = true
    setVideoMode('analysis')
  }
}

async function refreshStatus() {
  try {
    const response = await fetch(`${backendUrl}/api/v1/health-check`, { cache: 'no-store' })
    const data = await response.json()
    if (!response.ok) throw new Error(data.detail || 'Не може да се вчита здравствената проверка.')
    const previousStatus = state.value?.status
    state.value = data as HealthCheckState
    error.value = state.value.error || ''
    if (state.value.status === 'completed' && (previousStatus !== 'completed' || !frames.value.length)) {
      try { await loadFrames() } catch (err) { error.value = err instanceof Error ? err.message : 'Означените кадри не се достапни.' }
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Бекендот не е достапен.'
  }
}

async function startAnalysis() {
  if (loading.value || state.value?.status === 'running') return
  loading.value = true
  error.value = ''
  frames.value = []
  framesReady.value = false
  stopSequence()
  setVideoMode('source')
  if (state.value) state.value = { ...state.value, status: 'running', report: null }
  try {
    const response = await fetch(`${backendUrl}/api/v1/health-check/run`, { method: 'POST' })
    const data = await response.json()
    if (!response.ok) throw new Error(data.detail || 'Анализата не може да започне.')
    await refreshStatus()
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Анализата не може да започне.'
    if (state.value) state.value = { ...state.value, status: 'error' }
  } finally { loading.value = false }
}

function resultLabel(track: HealthTrack) {
  if (track.status === 'possible_mobility_issue') return 'Потребна е проверка на движењето'
  if (track.status === 'no_flag_in_observed_gait') return 'Не е забележан сигнал во овој клип'
  return 'Недоволно докази'
}
function featureLabel(key: string) {
  return ({ front_asymmetry: 'Асиметрија на предните нозе', hind_asymmetry: 'Асиметрија на задните нозе', head_bob_range: 'Движење на главата', front_timing_cv: 'Варијација во ритамот напред', hind_timing_cv: 'Варијација во ритамот назад' } as Record<string, string>)[key] || key
}
function percent(value: number | null | undefined) {
  return value == null ? 'Нема доволно податоци' : `${Math.round(value * 100)}%`
}
function seconds(value: number) { return `${value.toFixed(1)} сек.` }

onMounted(() => {
  void refreshStatus()
  pollTimer = window.setInterval(() => void refreshStatus(), 2000)
})
onUnmounted(() => {
  if (pollTimer) clearInterval(pollTimer)
  stopSequence()
})
</script>

<template>
  <div class="page-heading">
    <div><p class="eyebrow">НАБЉУДУВАЊЕ НА ДВИЖЕЊЕТО</p><h1>Проверка на здравје</h1></div>
    <HeartPulse :size="27" class="heading-icon" />
  </div>

  <section v-if="state?.videoAvailable" class="health-video-section">
    <div class="health-video card">
      <img v-if="videoMode === 'analysis' && frameUrl" :src="frameUrl" class="health-annotated-frame" alt="Кадар со скелетна анализа на кравата" decoding="async" />
      <video v-else :key="sourceVideoUrl" :src="sourceVideoUrl" controls autoplay muted loop playsinline preload="metadata" aria-label="Оригинално видео од кравата" />
    </div>
  </section>
  <div v-else class="health-video-empty empty-state card"><div class="calm-icon"><HeartPulse :size="21" /></div><strong>Нема видео за прикажување</strong><p>Проверете ја локалната патека во HEALTH_VIDEO_PATH.</p></div>

  <div class="health-video-actions">
    <button v-if="state?.status !== 'running' && state?.videoAvailable && state?.analyzerReady" class="health-run-button" :disabled="loading" @click="startAnalysis"><Play :size="17" /> {{ loading ? 'Се стартува…' : state?.status === 'completed' ? 'Повтори анализа на здравје' : state?.status === 'error' ? 'Обиди се повторно' : 'Анализирај здравје' }}</button>
    <button v-if="state?.status === 'running'" class="health-run-button" disabled><RefreshCw :size="17" class="spin" /> Се анализира клипот…</button>
    <button v-if="state?.status === 'completed' && framesReady" class="health-overlay-toggle" :class="{ selected: videoMode === 'analysis' }" @click="setVideoMode(videoMode === 'analysis' ? 'source' : 'analysis')"><Activity :size="17" /> {{ videoMode === 'analysis' ? 'Оригинално видео' : 'Кадри со скелет' }}</button>
    <button v-if="videoMode === 'analysis' && framesReady" class="health-overlay-toggle" @click="toggleSequence"><Pause v-if="sequencePlaying" :size="17" /><Play v-else :size="17" /> {{ sequencePlaying ? 'Пауза' : 'Продолжи' }}</button>
  </div>

  <p v-if="error" class="health-error" role="alert">{{ error }}</p>
  <p v-if="!state?.videoAvailable" class="health-inline-error">{{ state ? 'Локалното видео не е конфигурирано во бекендот.' : 'Се поврзуваме со бекендот…' }}</p>

  <section v-if="state?.status === 'completed' && state.report" class="health-report card" aria-live="polite">
    <div class="health-report-top">
      <div class="health-report-icon" :class="issueTracks.length ? 'issue' : evaluatedTracks.length ? 'ok' : 'unknown'">
        <AlertTriangle v-if="issueTracks.length" :size="23" />
        <Check v-else-if="evaluatedTracks.length" :size="23" />
        <CircleHelp v-else :size="23" />
      </div>
      <div><p class="eyebrow">АНАЛИЗА НА КЛИПОТ</p><h2>{{ issueTracks.length ? 'Потребен е стручен преглед' : evaluatedTracks.length ? 'Нема означено отстапување' : 'Нема доволно докази' }}</h2></div>
    </div>
    <p class="health-report-summary">
      {{ issueTracks.length ? `${issueTracks.length} следена крава има сигнал за преглед на движењето.` : evaluatedTracks.length ? 'Не е забележан сигнал во анализираниот прозорец на одење.' : 'Скриптата не доби доволно јасни и континуирани кадри за оценка.' }}
    </p>
    <article v-for="track in tracks" :key="track.track_id" class="health-track">
      <div class="health-track-head"><strong>Крава во снимката</strong><span class="health-result" :class="track.status">{{ resultLabel(track) }}</span></div>
      <p>{{ track.reason }}</p>
      <dl class="health-features">
        <div v-for="(value, key) in track.features" :key="key"><dt>{{ featureLabel(String(key)) }}</dt><dd>{{ percent(value as number | null) }}</dd></div>
        <div><dt>Видливо одење</dt><dd>{{ percent(track.view_fraction) }}</dd></div>
        <div><dt>Временски прозорец</dt><dd>{{ seconds(track.window_seconds) }}</dd></div>
      </dl>
    </article>
    <div class="health-summary-stats">
      <div><strong>{{ state.report.frames }}</strong><span>кадри анализирани</span></div>
      <div><strong>{{ state.report.pose_inferences }}</strong><span>проценки на положба</span></div>
      <div><strong>{{ seconds(state.report.elapsed_seconds) }}</strong><span>време за обработка</span></div>
    </div>
    <p class="health-disclaimer"><AlertTriangle :size="16" /> Ова е експериментален скрининг на движењето, не ветеринарна дијагноза. Недостигот на аларм не докажува дека кравата е здрава. Побарајте ветеринарна проверка.</p>
  </section>
  <section v-else-if="state?.status === 'idle' || state?.status === 'error'" class="health-status-card card" aria-live="polite">
    <div class="health-report-icon" :class="state.status === 'error' ? 'issue' : 'unknown'"><Activity :size="23" /></div>
    <div class="health-status-copy"><strong>{{ state.status === 'error' ? 'Анализата не успеа' : 'Подготвено за проверка' }}</strong><p>Анализата ги следи видливите точки и ритамот на одење.</p></div>
  </section>
</template>
