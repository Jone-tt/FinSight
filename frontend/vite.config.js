import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [vue()],
  server: {
    host: '127.0.0.1',
    port: 3011,
    strictPort: true,
    proxy: { '/api': 'http://127.0.0.1:8787' },
  },
})
