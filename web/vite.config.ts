import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [react()],
  server: { proxy: { '/api': 'http://localhost:8000' } },
  // No data: URLs: the Content-Security-Policy only allows fonts and scripts from our own origin.
  build: { assetsInlineLimit: 0 },
})
