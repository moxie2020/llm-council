import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// https://vite.dev/config/
const backend = 'http://localhost:8001'

export default defineConfig({
  plugins: [react()],
  server: {
    // Proxy API and auth routes so dev runs same-origin, like production.
    proxy: {
      '/api': backend,
      '/login': backend,
      '/logout': backend,
    },
  },
})
