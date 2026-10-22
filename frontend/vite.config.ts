import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In dev, proxy API calls to the backend (uvicorn on :8480).
const backend = process.env.AMY_BACKEND_URL ?? "http://localhost:8480";

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/api": backend,
      "/health": backend,
    },
  },
});
