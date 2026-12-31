import { readFileSync } from "node:fs"
import { defineConfig } from "vite"

export default defineConfig(({ mode }) => ({
  base: mode === "buckyos" ? "/" : "./",
  build: { assetsInlineLimit: 0 },
  plugins: [{
    name: "client-notices",
    generateBundle() {
      const notices = ["USDB Explorer · Third-party notices", "USDB logo supplied by the project."]
      for (const name of ["react", "react-dom", "scheduler", "lucide-react", "@scure/base", "@noble/hashes"]) {
        const read = (file: string) => readFileSync(new URL(`./node_modules/${name}/${file}`, import.meta.url), "utf8")
        const {version, license} = JSON.parse(read("package.json"))
        notices.push(`${name} ${version} (${license})\n${read("LICENSE")}`)
      }
      this.emitFile({type: "asset", fileName: "NOTICE.txt", source: notices.join("\n\n")})
    },
  }],
}))
