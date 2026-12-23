// Plan 1 UNS Explorer: second committed IIFE bundle (React 19 included) written
// straight into the OES static folder, where uns_explorer_tags.py inlines it.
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
      entry: here("./src/uns/main.tsx"),
      name: "OesUnsExplorerBundle",
      formats: ["iife"],
      fileName: () => "uns_explorer.js",
    },
  },
});
