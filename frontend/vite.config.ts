import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

export default defineConfig(({ mode }) => ({
  plugins: [react(), tailwindcss()],
  // A deliberate preview build never silently substitutes samples for live API data.
  // Define only this public flag; credentials must stay on the Python backend.
  define: mode === 'preview' ? { 'import.meta.env.VITE_PREVIEW_MODE': JSON.stringify('true') } : {},
  build: {
    // Built into the Python package so `pip install autoclip` ships the UI —
    // the wheel only includes backend/autoclip, and FastAPI serves it from there.
    outDir: '../backend/autoclip/static',
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
}))
