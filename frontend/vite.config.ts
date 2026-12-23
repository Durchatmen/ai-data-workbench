import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    // 开发时代理到 FastAPI，页面沿用发布版的相对 API 路径。
    proxy: { '/api': process.env.WORKBENCH_API_ORIGIN ?? 'http://127.0.0.1:8000' },
  },
})
