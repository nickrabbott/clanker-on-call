import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'
import { fileURLToPath, URL } from 'node:url'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) } },
  // The server's CSP allows images from 'self' only, so never inline assets as data: URIs.
  build: { assetsInlineLimit: 0 },
  server: {
    host: '127.0.0.1',
    proxy: {
      '^/api/(status|maintenance(/decision)?|configuration|incidents/[a-f0-9-]+(/investigations)?|investigations/[a-f0-9-]+)$': {
        target: 'http://127.0.0.1:8080',
        changeOrigin: false,
      },
    },
  },
})
