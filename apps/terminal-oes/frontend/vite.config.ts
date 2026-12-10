/// <reference types="vitest/config" />
// D-119 spike: one IIFE bundle (React included) written straight into the OES
// static folder, where equipment_live_tags.py inlines it. The bundle is
// committed; CI rebuilds it and fails on any drift (see README.md).
import { defineConfig } from "vite";

const here = (path: string) => decodeURIComponent(new URL(path, import.meta.url).pathname);
const OUT_DIR = here("../execution/static/execution");

export default defineConfig({
  define: {
    "process.env.NODE_ENV": JSON.stringify("production"),
  },
  oxc: { jsx: { runtime: "automatic" } },
  publicDir: false,
  // The Vitest island tests read the real drawn map and the console template (`?raw`),
  // which sit outside frontend/. Allow the OES app folder explicitly.
  server: { fs: { allow: [here("."), here("..")] } },
  build: {
    outDir: OUT_DIR,
    // The static folder holds the vanilla console scripts: never wipe it.
    emptyOutDir: false,
    copyPublicDir: false,
    sourcemap: false,
    target: "es2020",
    minify: true,
    reportCompressedSize: true,
    lib: {
      entry: here("./src/main.tsx"),
      name: "OesReactConsoleSpikeBundle",
      formats: ["iife"],
      fileName: () => "react_console_spike.js",
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    include: ["src/**/*.test.{ts,tsx}"],
    restoreMocks: true,
  },
});
