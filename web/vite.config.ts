import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 开发时把 /api 与 /figures 转发给后端（默认本机 uvicorn 8000；e2e 用模拟后端时改 API_TARGET）
const target = process.env.API_TARGET || 'http://127.0.0.1:8000'
const proxy = { '/api': { target, changeOrigin: false }, '/figures': { target, changeOrigin: false } }

export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy },
  preview: { port: 4173, proxy },
  build: { outDir: 'dist', sourcemap: false },
})
