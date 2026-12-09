import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const isDemo = mode === 'demo'
  return {
    plugins: [react()],
    base: isDemo ? (process.env.VITE_BASE_PATH || './') : '/',
    define: isDemo
      ? {
          'import.meta.env.VITE_STATIC_DEMO': JSON.stringify('1'),
          'import.meta.env.VITE_API_BASE': JSON.stringify(''),
        }
      : undefined,
    build: {
      outDir: isDemo ? 'dist-demo' : 'dist',
      emptyOutDir: true,
    },
  }
})
