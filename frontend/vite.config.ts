import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { viteStaticCopy } from "vite-plugin-static-copy";

export default defineConfig({
  base: "./",
  plugins: [
    react(),
    viteStaticCopy({
      targets: [
        {
          src: "node_modules/pdfjs-dist/cmaps",
          dest: "pdfjs",
        },
        {
          src: "node_modules/pdfjs-dist/standard_fonts",
          dest: "pdfjs",
        },
        {
          src: "node_modules/pdfjs-dist/wasm",
          dest: "pdfjs",
        },
        {
          src: "node_modules/pdfjs-dist/iccs",
          dest: "pdfjs",
        },
      ],
    }),
  ],
  build: {
    outDir: "../frontend_dist",
    emptyOutDir: true,
    sourcemap: false,
  },
  server: {
    host: "127.0.0.1",
    proxy: {
      "/api": "http://127.0.0.1:8765",
    },
  },
});
