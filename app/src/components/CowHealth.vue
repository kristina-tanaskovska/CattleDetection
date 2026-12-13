<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { Activity, AlertTriangle, Check, CircleHelp, HeartPulse, Play, RefreshCw } from 'lucide-vue-next'
import type { HealthCheckState, HealthTrack } from '../types'

const backendUrl = (import.meta.env.VITE_BACKEND_URL || 'http://127.0.0.1:8000').replace(/\/+$/, '')
const state = ref<HealthCheckState | null>(null)
const loading = ref(false)
const error = ref('')
const videoMode = ref<'source' | 'annotated'>('source')
const videoVersion = ref(0)
let pollTimer: number | undefined

const tracks = computed(() => state.value?.report?.tracks || [])
const issueTracks = computed(() => tracks.value.filter(track => track.status === 'possible_mobility_issue'))
const evaluatedTracks = computed(() => tracks.value.filter(track => track.status !== 'insufficient_evidence'))
const videoUrl = computed(() => {
  const endpoint = videoMode.value === 'annotated' && state.value?.status === 'completed'
    ? '/api/v1/health-check/annotated.mp4'
    : '/api/v1/health-check/source.mp4'
  return `${backendUrl}${endpoint}?v=${videoVersion.value}`
})

async function refreshStatus() {
  try {
    const response = await fetch(`${backendUrl}/api/v1/health-check`, { cache: 'no-store' })
    const data = await response.json()
    if (!response.ok) throw new Error(data.detail || 'Не може да се вчита здравствената проверка.')
    const previousStatus = state.value?.status
    state.value = data as HealthCheckState
    if (state.value.status === 'completed' && previousStatus !== 'completed') {
      videoMode.value = 'annotated'
      videoVersion.value = Date.now()
    }
    error.value = state.value.error || ''
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Бекендот не е достапен.'
  }
}

async function startAnalysis() {
  loading.value = true
  error.value = ''
  try {
    const response = await fetch(`${backendUrl}/api/v1/health-check/run`, { method: 'POST' })
    const data = await response.json()
    if (!response.ok) throw new Error(data.detail || 'Анализата не може да започне.')
    videoMode.value = 'source'
    await refreshStatus()
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Анализата не може да започне.'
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
onUnmounted(() => { if (pollTimer) clearInterval(pollTimer) })
</script>

<template>
  <div class="page-heading">
    <div><p class="eyebrow">ПОСМАТРАЊЕ НА ОДЕЊЕТО</p><h1>Проверка на здравје</h1></div>
    <HeartPulse :size="27" class="heading-icon" />
  </div>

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
      <div class="health-track-head"><strong>Крава {{ track.track_id }}</strong><span class="health-result" :class="track.status">{{ resultLabel(track) }}</span></div>
      <p>{{ track.reason }}</p>
      <dl class="health-features">
        <div v-for="(value, key) in track.features" :key="key"><dt>{{ featureLabel(String(key)) }}</dt><dd>{{ percent(value as number | null) }}</dd></div>
        <div><dt>Видливо одење</dt><dd>{{ percent(track.view_fraction) }}</dd></div>
        <div><dt>Временски прозорец</dt><dd>{{ seconds(track.window_seconds) }}</dd></div>
      </dl>
    </article>
    <p class="health-disclaimer"><AlertTriangle :size="16" /> Ова е експериментален скрининг на движењето, не ветеринарна дијагноза. Недостигот на аларм не докажува дека кравата е здрава. Побарајте ветеринарна проверка.</p>
  </section>

  <section v-else class="health-status-card card" aria-live="polite">
    <div class="health-report-icon" :class="state?.status === 'running' ? 'working' : 'unknown'">
      <RefreshCw v-if="state?.status === 'running'" :size="23" class="spin" />
      <Activity v-else :size="23" />
    </div>
    <div class="health-status-copy">
      <strong>{{ state?.status === 'running' ? 'Се анализира клипот…' : state?.status === 'error' ? 'Анализата не успеа' : 'Подготвено за проверка' }}</strong>
      <p>{{ state?.status === 'running' ? 'Прво извршување може да преземе модел за проценка на пози.' : 'Анализата ги следи видливите точки и ритамот на одење.' }}</p>
    </div>
    <button v-if="state?.status !== 'running' && state?.videoAvailable && state?.analyzerReady" class="health-run-button" :disabled="loading" @click="startAnalysis"><Play :size="17" /> {{ loading ? 'Се стартува…' : state?.status === 'error' ? 'Обиди се повторно' : 'Анализирај го клипот' }}</button>
    <p v-if="!state?.videoAvailable" class="health-inline-error">Локалното видео не е конфигурирано. Поставете HEALTH_VIDEO_PATH во бекендот.</p>
    <p v-else-if="!state?.analyzerReady" class="health-inline-error">Скриптата за анализа не е достапна во бекендот.</p>
  </section>

  <p v-if="error" class="health-error" role="alert">{{ error }}</p>

  <section class="health-video-section">
    <div class="section-head"><div><p class="eyebrow">{{ videoMode === 'annotated' ? 'ВИДЕО СО ОЗНАКИ' : 'ОРИГИНАЛНА СНИМКА' }}</p><h2>{{ videoMode === 'annotated' ? 'Анализирани движења' : 'Крава во страничен поглед' }}</h2></div></div>
    <div v-if="state?.videoAvailable" class="health-video card">
      <video :key="videoUrl" :src="videoUrl" controls autoplay muted loop playsinline preload="metadata" aria-label="Видео од кравата за проверка на движењето" />
    </div>
    <div v-else class="empty-state card"><div class="calm-icon"><HeartPulse :size="21" /></div><strong>Нема видео за прикажување</strong><p>Додадете локална патека за снимката во конфигурацијата на бекендот.</p></div>
    <div v-if="state?.status === 'completed'" class="health-video-switch" role="group" aria-label="Избор на видео">
      <button :class="{ selected: videoMode === 'source' }" @click="videoMode = 'source'">Оригинал</button>
      <button :class="{ selected: videoMode === 'annotated' }" @click="videoMode = 'annotated'">Со анализа</button>
    </div>
  </section>
</template>
