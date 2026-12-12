import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { VitePWA } from 'vite-plugin-pwa'

export default defineConfig(() => ({
  plugins: [vue(), VitePWA({
    strategies: 'injectManifest', srcDir: 'src', filename: 'service-worker.ts',
    registerType: 'autoUpdate',
    includeAssets: ['icons/icon-192.png'],
    manifest: {
      name: 'Пасиште — Следење на стадото',
      short_name: 'Пасиште',
      description: 'Следете го вашето стадо едноставно и сигурно.',
      theme_color: '#2e5939', background_color: '#f7f8f3', display: 'standalone',
      lang: 'mk', start_url: '/',
      icons: [
        { src: '/icons/icon-192.png', sizes: '192x192', type: 'image/png' },
        { src: '/icons/icon-512.png', sizes: '512x512', type: 'image/png', purpose: 'any' },
      ],
    },
    injectManifest: { globPatterns: ['**/*.{js,css,html,svg,png,webmanifest}'] },
  })],
}))
