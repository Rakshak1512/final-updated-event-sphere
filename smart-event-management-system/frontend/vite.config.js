import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const targetUrl = (env.VITE_API_URL || "http://127.0.0.1:8000")
    .replace(/\/api\/?$/, "")
    .replace("://localhost:", "://127.0.0.1:");

  return {
    plugins: [react()],
    build: {
      chunkSizeWarningLimit: 650,
      rollupOptions: {
        output: {
          manualChunks(id) {
            if (id.includes("node_modules")) {
              if (id.includes("react-dom") || id.includes("react-router") || id.includes("\\react\\") || id.includes("/react/")) {
                return "vendor-react";
              }
              if (id.includes("firebase")) {
                return "vendor-firebase";
              }
              if (id.includes("jspdf") || id.includes("html2canvas")) {
                return "vendor-pdf";
              }
              if (id.includes("chart.js") || id.includes("react-chartjs-2")) {
                return "vendor-charts";
              }
              if (id.includes("framer-motion")) {
                return "vendor-motion";
              }
              if (id.includes("html5-qrcode") || id.includes("qrcode")) {
                return "vendor-qr";
              }
            }
          },
        },
      },
    },
    server: {
      host: "0.0.0.0",
      port: 5173,
      allowedHosts: true,
      proxy: {
        "/api": {
          target: targetUrl,
          changeOrigin: true,
          ws: true,
        },
        "/uploads": {
          target: targetUrl,
          changeOrigin: true,
        },
      },
    },
  };
});
