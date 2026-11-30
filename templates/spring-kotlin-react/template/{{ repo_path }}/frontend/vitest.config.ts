// Vitest config as its own file, matching the hono preset and the backends: the `test`
// block does not belong in vite.config.ts, where the vite/vitest type versions have to
// agree for it to compile at all.
import path from 'node:path'
import { defineConfig } from 'vitest/config'

export default defineConfig({
  test: {
    globals: true,
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    coverage: {
      provider: 'v8',
      // Measure the application. Without `include` the scaffold counted postcss and
      // tailwind configs and its bootstrap as untested source and measured 17% against the
      // gate's 80% — born red (B-01 pilot).
      include: ['src/**/*.{ts,tsx}'],
      exclude: [
        '**/*.test.{ts,tsx}',
        'src/test/**',
        'src/vite-env.d.ts',
        // The DOM entry point: it only mounts the providers and the router into #root,
        // which a unit test does not have. The router and the shell are covered by
        // src/lib/router.test.tsx.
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
