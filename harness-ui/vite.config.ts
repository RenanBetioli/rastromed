import {defineConfig} from 'vite';
import react from '@vitejs/plugin-react';

// Built into ../harness-dist and served by the Python server at /harness/.
export default defineConfig({
  plugins: [react()],
  base: './',
  build: {
    outDir: '../harness-dist',
    emptyOutDir: true,
  },
});
