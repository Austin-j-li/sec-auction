import { execFileSync } from 'node:child_process';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

const rules = execFileSync(process.env.PYTHON || 'python3', ['-m', 'cockpit.frontend'], {
  cwd: new URL('../..', import.meta.url), encoding: 'utf8',
});

export default defineConfig({
  define: { __COCKPIT__: rules },
  plugins: [react()],
  build: { outDir: '../dist', emptyOutDir: true },
  server: { proxy: { '/api': 'http://127.0.0.1:8778' } },
});
