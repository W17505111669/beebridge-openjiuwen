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
