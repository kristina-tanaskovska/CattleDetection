<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { Maximize, Play, WifiOff } from 'lucide-vue-next'
import type { DetectionBox } from '../types'

const props = withDefaults(defineProps<{
  url?: string
  connected: boolean
  overlay: boolean
  separatedCount: number
  detections: DetectionBox[]
  allowDetections: boolean
  annotated?: boolean
  trackingId?: string
  timestamp: string
  demo: boolean
  reconnecting?: boolean
}>(), { url: '', trackingId: '', annotated: false })
const imageRef = ref('')
const feedRoot = ref<HTMLElement | null>(null)
const frameState = ref<'loading' | 'ready' | 'error'>('loading')
watch(() => props.url, () => { frameState.value = 'loading'; refreshImage() })
let refreshTimer: number | undefined
const isImage = computed(() => /\.(jpe?g|png|gif|webp)(\?|$)|\.mjpeg(\?|$)/i.test(props.url))
const isVideo = computed(() => /\.(mp4|webm)(\?|$)/i.test(props.url))
const imageSrc = computed(() => {
  if (!props.url) return ''
  return imageRef.value || props.url
})
function refreshImage() {
  if (!props.url || isVideo.value || /mjpeg(\?|$)/i.test(props.url)) return
  try {
    const url = new URL(props.url)
    url.searchParams.set('_frame', String(Date.now()))
    imageRef.value = url.toString()
  } catch { imageRef.value = `${props.url}${props.url.includes('?') ? '&' : '?'}_frame=${Date.now()}` }
}
function fullscreen(el: HTMLElement | null) { if (el?.requestFullscreen) void el.requestFullscreen() }
onMounted(() => { refreshImage(); refreshTimer = window.setInterval(refreshImage, 4000) })
onUnmounted(() => { if (refreshTimer) clearInterval(refreshTimer) })
</script>

<template>
  <div class="feed-card" ref="feedRoot">
    <div class="feed-tools"><span class="live-indicator"><i></i>{{ demo ? 'ДЕМО СНИМКА' : 'ПРЕНОС ОД КАМЕРА' }}</span><button class="feed-icon" aria-label="Цел екран" @click="fullscreen(feedRoot)"><Maximize :size="20"/></button></div>
    <video v-if="url && isVideo" class="feed-video" :src="url" autoplay muted loop playsinline controls aria-label="Пренос од камера" @playing="frameState = 'ready'" @waiting="frameState = 'loading'" @error="frameState = 'error'"></video>
    <img v-else-if="url && isImage" class="feed-image" :src="imageSrc" alt="Актуална слика од камерата" @load="frameState = 'ready'" @error="frameState = 'error'" />
    <img v-else-if="url" class="feed-video" :src="imageSrc" alt="Пренос од камерата" @load="frameState = 'ready'" @error="frameState = 'error'" />
    <div v-else class="pasture-scene" :class="{ disconnected: !connected }"><div class="sun"></div><div class="hills h1"></div><div class="hills h2"></div><div class="field"></div><span class="cow cow1">🐄</span><span class="cow cow2">🐄</span><span class="cow cow3">🐄</span><span class="cow cow4">🐄</span><span class="cow cow5">🐄</span><div class="scene-label"><Play :size="16"/> Илустрација за демо-преглед</div></div>
    <div v-if="overlay && allowDetections && !annotated && connected" class="detection-layer" :aria-label="demo ? 'Симулирани демо-ознаки' : 'AI-ознаки од мониторинг-сервисот'"><div v-for="box in detections" :key="box.trackingId" class="ai-box" :class="box.separated ? 'separated-box' : 'herd-box'" :style="{ left: `${box.x * 100}%`, top: `${box.y * 100}%`, width: `${box.width * 100}%`, height: `${box.height * 100}%` }"><span>{{ box.trackingId }} · {{ box.separated ? 'одвоена' : 'во стадото' }}</span></div></div>
    <div v-if="!connected" class="feed-overlay"><WifiOff :size="31"/><strong>{{ reconnecting ? 'Повторно се поврзуваме' : 'Нема врска со камерата' }}</strong><span>{{ reconnecting ? 'Почекајте неколку секунди.' : 'Ќе се обидеме повторно да се поврземе.' }}</span></div>
    <div v-else-if="url && frameState !== 'ready'" class="feed-overlay" aria-live="polite"><span v-if="frameState === 'loading'" class="loading-spinner"></span><WifiOff v-else :size="28"/><strong>{{ frameState === 'loading' ? 'Се вчитува преносот' : 'Преносот не е достапен' }}</strong><span>{{ frameState === 'loading' ? 'Ова може да потрае неколку секунди.' : 'Проверете ја врската со камерата.' }}</span></div>
    <div class="feed-caption"><span>{{ demo ? 'Пример од пасиште' : 'Камера кај пасиштето' }}</span><span>Последна слика: {{ timestamp }}</span></div>
  </div>
</template>
