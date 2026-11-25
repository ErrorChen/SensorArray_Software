import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    include: ["tests/frontend/**/*.test.ts", "tests/e2e/**/*.test.ts"],
    exclude: ["node_modules/**", "dist/**", "dist-electron/**", "release/**", ".venv/**"]
  }
});
