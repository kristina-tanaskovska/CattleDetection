<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { Maximize, WifiOff } from 'lucide-vue-next'

const props = withDefaults(defineProps<{
  url?: string
  feedConnected: boolean
  timestamp: string
  reconnecting?: boolean
  refreshIntervalMs?: number
}>(), { url: '', refreshIntervalMs: 4000 })
const imageRef = ref('')
const feedRoot = ref<HTMLElement | null>(null)
const frameState = ref<'loading' | 'ready' | 'error'>('loading')
watch(() => props.url, () => { frameState.value = 'loading'; imageRef.value = ''; refreshImage() })
let refreshTimer: number | undefined
const isImage = computed(() => /\.(jpe?g|png|gif|webp)(\?|$)|\.mjpeg(\?|$)/i.test(props.url))
const isVideo = computed(() => /\.(mp4|webm)(\?|$)/i.test(props.url))
const imageSrc = computed(() => imageRef.value || props.url)
const videoConnected = computed(() => props.feedConnected)
function refreshImage() {
  if (!props.url || isVideo.value || /mjpeg(\?|$)/i.test(props.url)) return
  try {
    const url = new URL(props.url)
    url.searchParams.set('_frame', String(Date.now()))
    imageRef.value = url.toString()
  } catch { imageRef.value = `${props.url}${props.url.includes('?') ? '&' : '?'}_frame=${Date.now()}` }
}
function fullscreen(el: HTMLElement | null) { if (el?.requestFullscreen) void el.requestFullscreen() }
onMounted(() => { refreshImage(); refreshTimer = window.setInterval(refreshImage, props.refreshIntervalMs) })
onUnmounted(() => { if (refreshTimer) clearInterval(refreshTimer) })
</script>

<template>
  <div class="feed-card" ref="feedRoot">
    <div class="feed-tools"><button class="feed-icon" aria-label="Цел екран" @click="fullscreen(feedRoot)"><Maximize :size="20"/></button></div>
    <video v-if="url && isVideo" class="feed-video" :src="url" autoplay muted loop playsinline controls aria-label="Пренос од камера" @playing="frameState = 'ready'" @waiting="frameState = 'loading'" @error="frameState = 'error'"></video>
    <img v-else-if="url" :class="isImage ? 'feed-image' : 'feed-video'" :src="imageSrc" alt="Пренос од главната камера" @load="frameState = 'ready'" @error="frameState = 'error'" />
    <div v-if="!url" class="feed-overlay"><WifiOff :size="31"/><strong>Главниот пренос не е поставен</strong><span>Адресата на камерата ќе се појави тука кога ќе биде поврзана.</span></div>
    <div v-else-if="!videoConnected" class="feed-overlay"><WifiOff :size="31"/><strong>{{ reconnecting ? 'Повторно се поврзуваме' : 'Нема врска со камерата' }}</strong><span>{{ reconnecting ? 'Почекајте неколку секунди.' : 'Ќе се обидеме повторно да се поврземе.' }}</span></div>
    <div v-else-if="frameState !== 'ready'" class="feed-overlay" aria-live="polite"><span v-if="frameState === 'loading'" class="loading-spinner"></span><WifiOff v-else :size="28"/><strong>{{ frameState === 'loading' ? 'Се вчитува преносот' : 'Преносот не е достапен' }}</strong><span>{{ frameState === 'loading' ? 'Ова може да потрае неколку секунди.' : 'Проверете ја врската со камерата.' }}</span></div>
    <div class="feed-caption"><span>{{ timestamp === 'нема податоци' ? 'Чекаме податоци' : `Последна слика: ${timestamp}` }}</span></div>
  </div>
</template>
