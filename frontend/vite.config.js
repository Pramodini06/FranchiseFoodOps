import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
const apiTarget = 'http://127.0.0.1:8765';
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    open: true,
    proxy: { '/api': { target: apiTarget, changeOrigin: true } }
  }
});
