import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const apiBase = env["VITE_API_BASE"] ?? "http://localhost:8005";

  return {
    plugins: [react()],
    server: {
      port: 5173,
      proxy: {
        "/api": { target: apiBase, changeOrigin: true },
        "/openapi.json": { target: apiBase, changeOrigin: true },
        "/health": { target: apiBase, changeOrigin: true },
        "/ready": { target: apiBase, changeOrigin: true },
      },
    },
    build: {
      rollupOptions: {
        output: {
          manualChunks(id: string) {
            if (id.includes("swagger-ui-react") || id.includes("swagger-ui")) return "swagger";
            if (id.includes("@xyflow/react")) return "flow";
            if (id.includes("d3-force")) return "d3";
            if (id.includes("react-router")) return "router";
            if (id.includes("@tanstack")) return "query";
            if (id.includes("node_modules/react/") || id.includes("node_modules/react-dom/")) return "react";
          },
        },
      },
    },
  };
});
