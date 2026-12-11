import react from '@vitejs/plugin-react'
import { defineConfig } from 'electron-vite'
import type { Plugin } from 'vite'

function rendererPolicy(): Plugin {
  return {
    name: 'openpilot-renderer-policy',
    transformIndexHtml(_html, context) {
      const dev = context.server !== undefined
      const policy = [
        "default-src 'none'",
        `script-src 'self'${dev ? " 'unsafe-inline'" : ''}`,
        `style-src 'self'${dev ? " 'unsafe-inline'" : ''}`,
        "img-src 'self' data:",
        `connect-src ${dev ? "'self' ws://127.0.0.1:*" : "'none'"}`,
        "base-uri 'none'",
        "form-action 'none'"
      ].join('; ')

      return [{
        tag: 'meta',
        attrs: { 'http-equiv': 'Content-Security-Policy', content: policy },
        injectTo: 'head-prepend'
      }]
    }
  }
}

export default defineConfig({
  main: {},
  preload: {},
  renderer: {
    plugins: [rendererPolicy(), react()],
    server: { host: '127.0.0.1', cors: false }
  }
})
