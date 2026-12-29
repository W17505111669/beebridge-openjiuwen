import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

import metadata from "./package.json";
const release = metadata.version.split(".").slice(0, 2).join(".");

export default defineConfig({
  define: { __BEEBRIDGE_RELEASE__: JSON.stringify(release) },
  plugins: [react(), tailwindcss(), {
    name: "beebridge-title",
    transformIndexHtml(html) {
      return html.replace("<title>BeeBridge —", "<title>BeeBridge " + release + " —");
    },
  }, {
    name: "beebridge-portable-assets",
    apply: "build",
    writeBundle(_, bundle) {
      // The distribution verifier restricts portable archives to tracked paths.
      const list = fileURLToPath(new URL("../../../scripts/portable-files.txt", import.meta.url));
      const prefix = "apps/ops_console/frontend/dist/assets/";
      const files = readFileSync(list, "utf8").trimEnd().split(/\r?\n/)
        .filter(name => !name.startsWith(prefix));
      const assets = Object.keys(bundle).filter(name => name.startsWith("assets/"))
        .map(name => prefix + name.slice("assets/".length));
      writeFileSync(list, [...files, ...assets].sort().join("\n") + "\n");
    },
  }],
  base: "/",
  build: {
    outDir: "../frontend/dist",
    emptyOutDir: true,
    sourcemap: false,
  },
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8100",
        changeOrigin: true,
      },
      "/ws": {
        target: "ws://127.0.0.1:8100",
        ws: true,
      },
      "/metrics": {
        target: "http://127.0.0.1:8100",
        changeOrigin: true,
      },
    },
  },
});
