import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// Dev-server proxy: the dashboard talks to the API as if it were same-origin
// (`/uploads/...`, `/admin/...`) so the exact same `fetch` calls work in dev
// (proxied to the API on :8000) and in production (built assets served
// *by* the API itself, see api/app.py's StaticFiles mount — genuinely
// same-origin then, no proxy involved).
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    proxy: {
      "/uploads": "http://localhost:8000",
      "/jobs": "http://localhost:8000",
      "/admin": "http://localhost:8000",
      "/stream": "http://localhost:8000",
      "/chaos": "http://localhost:8000",
      "/health": "http://localhost:8000",
    },
  },
  build: {
    outDir: "dist",
  },
});
