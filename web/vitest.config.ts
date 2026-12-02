import { defineConfig, mergeConfig } from 'vitest/config';
import viteConfig from './vite.config';

export default mergeConfig(viteConfig, defineConfig({
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    include: ['src/**/*.test.{ts,tsx}', 'scripts/**/*.test.ts'],
    restoreMocks: true,
    // A loaded host (other projects' test runs) made workers fail to start and axe/jsdom tests pass 5 s: fewer workers
    // and a 20-second limit per test. Tests with fake timers are unaffected; a real hang still fails.
    maxWorkers: 4,
    testTimeout: 20_000,
    hookTimeout: 30_000,
    // Tests never reach a network: an unexpected fetch fails the test (src/test/setup.ts).
  },
}));
