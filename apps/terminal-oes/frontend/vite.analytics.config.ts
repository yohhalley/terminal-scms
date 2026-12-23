// D-134 Slice 4 Analytics Ops KPI & Knowledge Graph UI: committed IIFE bundle
// (React 19 included) written into the OES static folder, where analytics_tags.py inlines it.
import { defineConfig } from "vite";

const here = (path: string) => decodeURIComponent(new URL(path, import.meta.url).pathname);
const OUT_DIR = here("../execution/static/execution");

export default defineConfig({
  define: {
    "process.env.NODE_ENV": JSON.stringify("production"),
  },
  oxc: { jsx: { runtime: "automatic" } },
  publicDir: false,
  build: {
    outDir: OUT_DIR,
    emptyOutDir: false,
    copyPublicDir: false,
    sourcemap: false,
    target: "es2020",
    minify: true,
    reportCompressedSize: true,
    lib: {
      entry: here("./src/analytics/main.tsx"),
      name: "OesAnalyticsConsoleBundle",
      formats: ["iife"],
      fileName: () => "analytics_console.js",
    },
  },
});
