// Vitest config lives in its own file, not in vite.config.ts: one file per tool, the same
// split the backend uses. (It was forced while vite was ^6 and vitest ^2 typed the config
// against different Vite majors; since the TS stack migration both resolve one Vite, and
// the split stays for clarity, not necessity.)
import path from 'node:path'
import { defineConfig } from 'vitest/config'

export default defineConfig({
  test: {
    globals: true,
    environment: 'jsdom',
    coverage: {
      provider: 'v8',
      // Measure the application. Without `include` the scaffold counted its bootstrap as
      // untested source and measured 47% against the gate's 80% — born red (B-01 pilot).
      include: ['src/**/*.{ts,tsx}'],
      exclude: [
        '**/*.test.{ts,tsx}',
        'src/vite-env.d.ts',
        // The DOM entry point: it only mounts <App /> into #root, which a unit test does
        // not have. App itself is covered by App.test.tsx.
        'src/main.tsx',
      ],
    },
  },
  resolve: {
    alias: {
      '@': path.resolve(import.meta.dirname, './src'),
    },
  },
})
