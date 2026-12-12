import { defineConfig } from 'vite'
import { loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import { VitePWA } from 'vite-plugin-pwa'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const firebaseConfig = {
    apiKey: env.VITE_FIREBASE_API_KEY || '', authDomain: env.VITE_FIREBASE_AUTH_DOMAIN || '',
    projectId: env.VITE_FIREBASE_PROJECT_ID || '', storageBucket: env.VITE_FIREBASE_STORAGE_BUCKET || '',
    messagingSenderId: env.VITE_FIREBASE_MESSAGING_SENDER_ID || '', appId: env.VITE_FIREBASE_APP_ID || '',
  }
  return {
  define: { __FIREBASE_CONFIG__: JSON.stringify(firebaseConfig) },
  plugins: [vue(), VitePWA({
    strategies: 'injectManifest', srcDir: 'src', filename: 'service-worker.ts',
    registerType: 'autoUpdate',
    includeAssets: ['icons/icon.svg'],
    manifest: {
      name: 'HerdWatch — Следење на стадото',
      short_name: 'HerdWatch',
      description: 'Следете го вашето стадо едноставно и сигурно.',
      theme_color: '#2e5939', background_color: '#f7f8f3', display: 'standalone',
      lang: 'mk', start_url: '/',
      icons: [
        { src: '/icons/icon-192.png', sizes: '192x192', type: 'image/png' },
        { src: '/icons/icon-512.png', sizes: '512x512', type: 'image/png', purpose: 'any maskable' },
        { src: '/icons/icon.svg', sizes: 'any', type: 'image/svg+xml', purpose: 'any maskable' },
      ],
    },
    injectManifest: { globPatterns: ['**/*.{js,css,html,svg,png,webmanifest}'] },
  })],
  }
})
