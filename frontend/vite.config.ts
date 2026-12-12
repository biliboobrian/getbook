import { defineConfig } from 'vite'
import { VitePWA } from 'vite-plugin-pwa'

export default defineConfig({
  build: {
    rollupOptions: {
      // deux pages : l'application et l'administration (/admin/)
      input: { main: 'index.html', admin: 'admin/index.html' },
    },
  },
  server: {
    // En dev, /api est proxifié vers le backend local
    proxy: { '/api': 'http://localhost:8000' },
  },
  plugins: [
    VitePWA({
      registerType: 'autoUpdate',
      pwaAssets: { config: true, overrideManifestIcons: true },
      manifest: {
        name: 'GetBook',
        short_name: 'GetBook',
        description: 'Métadonnées de livres : titre, auteur, jaquette, synopsis, éditeur',
        lang: 'fr',
        theme_color: '#1f4e79',
        background_color: '#ffffff',
        display: 'standalone',
        start_url: '/',
        scope: '/',
      },
      workbox: {
        globPatterns: ['**/*.{js,css,html,svg,png,ico,webmanifest}'],
        // l'administration n'est ni mise en cache ni servie hors ligne
        globIgnores: ['admin/**', 'assets/admin-*'],
        navigateFallbackDenylist: [/^\/api\//, /^\/docs/, /^\/admin/],
        runtimeCaching: [
          {
            // Jaquettes (Google Books, Open Library)
            urlPattern: ({ request }) => request.destination === 'image',
            handler: 'CacheFirst',
            options: {
              cacheName: 'covers',
              expiration: { maxEntries: 150, maxAgeSeconds: 60 * 60 * 24 * 30, purgeOnQuotaError: true },
              cacheableResponse: { statuses: [0, 200] },
            },
          },
          {
            urlPattern: ({ url }) => url.pathname.startsWith('/api/') && !/^\/api\/(admin|downloads|media)\//.test(url.pathname),
            handler: 'NetworkFirst',
            options: {
              cacheName: 'api',
              networkTimeoutSeconds: 10,
              expiration: { maxEntries: 50, maxAgeSeconds: 60 * 60 * 24 },
            },
          },
        ],
      },
      devOptions: { enabled: true, type: 'module' },
    }),
  ],
})
