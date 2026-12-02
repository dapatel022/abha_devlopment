import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';
import { previewHeadersPlugin } from './src/preview-headers-plugin';
import { API_TARGET } from './src/security-headers';

// One origin for the browser: /api is forwarded to the local API, so the API needs no CORS (WD-1).
const proxy = { '/api': { target: API_TARGET, changeOrigin: false } };

export default defineConfig({
  plugins: [react(), previewHeadersPlugin()],
  server: { host: '127.0.0.1', port: 5173, strictPort: true, proxy },
  preview: { host: '127.0.0.1', port: 5173, strictPort: true, proxy },
  build: { manifest: true, sourcemap: false },
});
