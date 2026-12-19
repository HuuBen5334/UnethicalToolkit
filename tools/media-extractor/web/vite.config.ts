import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// `npm run dev` proxies /api to the local server (python -m server, port 47652).
// changeOrigin makes the Host header match the server's Host check; start the server with
// MEDIA_EXTRACTOR_EXTRA_ORIGINS=http://localhost:5173 so it accepts the dev page's Origin.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    proxy: { "/api": { target: "http://127.0.0.1:47652", changeOrigin: true } },
  },
});
