import { defineConfig } from "vite"

export default defineConfig(({ mode }) => ({
  base: mode === "buckyos" ? "/" : "./",
  build: { assetsInlineLimit: 0 },
}))
