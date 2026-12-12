import { defineConfig, minimal2023Preset as preset } from '@vite-pwa/assets-generator/config'

// Génère favicon, icônes PWA (64/192/512/maskable) et apple-touch-icon depuis public/logo.svg
export default defineConfig({
  headLinkOptions: { preset: '2023' },
  preset,
  images: ['public/logo.svg'],
})
