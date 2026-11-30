/// <reference types="vitest/config" />
import { dirname } from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// The SPA talks only to FastAPI (revamp contract §4): /api/workbench/* and /api/optimal-path/*.
// WORKBENCH_API_URL lets a test instance (e.g. :8020) stand in for the shared API;
// scripts/start-workbench.ps1 passes WORKBENCH_API_PORT instead.
const api = process.env.WORKBENCH_API_URL || `http://127.0.0.1:${process.env.WORKBENCH_API_PORT || 8010}`
// The API (workbench/security.py) checks Host as well as Origin: changeOrigin: true is required, it
// rewrites Host to 127.0.0.1:<port>, which the API trusts.
const proxy = { '/api': { target: api, changeOrigin: true } }
// Explicit root so `vite --config website/app/vite.config.ts` works from the repo root.
const root = dirname(fileURLToPath(import.meta.url))

// Listen on this machine only unless WORKBENCH_HOST says otherwise (e.g. 0.0.0.0); Tailscale reaches
// the launcher's 127.0.0.1 server through `tailscale serve`. WORKBENCH_ALLOWED_HOSTS (comma-separated)
// limits the accepted hostnames, each also by its first label (the MagicDNS short name); unset, any
// hostname is accepted. localhost and IP addresses are always accepted.
const host = process.env.WORKBENCH_HOST || '127.0.0.1'
const named = (process.env.WORKBENCH_ALLOWED_HOSTS ?? '').split(',').map((name) => name.trim()).filter(Boolean)
const allowedHosts = named.length ? [...new Set(named.flatMap((name) => [name, name.split('.')[0]]).filter(Boolean))] : true

export default defineConfig({
  root,
  plugins: [react(), tailwindcss()],
  server: { host, allowedHosts, port: 5174, strictPort: true, proxy },
  preview: { host, allowedHosts, port: 5174, strictPort: true, proxy },
  build: { outDir: 'dist', emptyOutDir: true, chunkSizeWarningLimit: 1600 },
  test: { environment: 'node', include: ['src/**/*.test.ts'] },
})
