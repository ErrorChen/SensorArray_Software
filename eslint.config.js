import js from "@eslint/js";
import tseslint from "typescript-eslint";

export default [
  {
    ignores: [
      "dist/**",
      "dist-electron/**",
      "dist-backend/**",
      "build/**",
      "release/**",
      "node_modules/**",
      ".venv/**",
      "venv/**",
      "validation_artifacts/**",
      "exports/**",
      "artifacts/**",
      "eslint.config.js",
      "vite.config.ts",
      "vitest.config.ts",
      "electron/devLauncher.cjs",
      // Standalone headed HIL orchestration is checked with `node --check`;
      // it is plain ESM rather than part of a TypeScript project.
      "tests/hil/**",
      // This standalone runner launches the already-built executable with
      // Playwright Electron and is likewise syntax-checked by Node directly.
      "tests/e2e/packagedSmoke.mjs"
    ]
  },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    languageOptions: {
      parserOptions: {
        project: ["./tsconfig.json", "./tsconfig.electron.json", "./tsconfig.e2e.json"]
      }
    }
  }
];
