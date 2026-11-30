import path from 'node:path'
import { defineConfig } from 'vitest/config'

export default defineConfig({
  test: {
    globals: true,
    environment: 'node',
    setupFiles: ['./src/test/setup.ts'],
    // The DEFAULT lane must stay Docker-free. Without this exclude, vitest's default
    // `**/*.test.ts` swallowed src/db/*.integration.test.ts — which has no Testcontainers
    // setup of its own, because vitest.integration.config.ts owns that — so `mise run
    // test` tried to reach a real database and failed with ECONNREFUSED on a clean
    // machine. Integration tests have exactly one entry point:
    //   mise run backend:test:integration   (vitest.integration.config.ts)
    exclude: ['src/**/*.integration.test.ts', 'node_modules', 'dist'],
    coverage: {
      provider: 'v8',
      reporter: ['text', 'json', 'html'],
      // Measure the application, not the tooling around it. Without `include`, v8 counted
      // vitest.config.ts and drizzle.config.ts as untested source, and the scaffold measured
      // 22% against the gate's 80% — born red on its first CI run (found by the B-01 pilot).
      include: ['src/**/*.ts'],
      exclude: [
        '**/*.test.ts',
        '**/*.spec.ts',
        'src/test/**',
        // The process entry point: it only calls serve() with the app createApp() builds,
        // which src/app.test.ts covers. Nothing here a unit test could assert.
        'src/index.ts',
        // Database wiring and schema: they need a real PostgreSQL, so they are exercised by
        // the integration lane (mise run backend:test:integration), never the unit lane.
        'src/config/database.ts',
        'src/db/**',
      ],
    },
  },
  resolve: {
    alias: {
      '@': path.resolve(import.meta.dirname, './src'),
    },
  },
})
