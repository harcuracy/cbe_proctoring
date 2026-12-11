import {defineConfig} from 'vite';
import {fileURLToPath} from 'node:url';
import {readFileSync} from 'node:fs';

const monitorFiles = new Map([
  ['silero_vad_v5.onnx', '../node_modules/@ricky0123/vad-web/dist/silero_vad_v5.onnx'],
  ['vad.worklet.bundle.min.js', '../node_modules/@ricky0123/vad-web/dist/vad.worklet.bundle.min.js'],
  ['ort-wasm-simd-threaded.wasm', '../node_modules/onnxruntime-web/dist/ort-wasm-simd-threaded.wasm'],
  ['ort-wasm-simd-threaded.mjs', '../node_modules/onnxruntime-web/dist/ort-wasm-simd-threaded.mjs'],
].map(([name, path]) => [name, fileURLToPath(new URL(path, import.meta.url))]));

function localMonitorAssets() {
  return {name: 'local-monitor-assets',
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const name = req.url?.split('?')[0].replace('/monitor-assets/', '');
        if (!req.url?.startsWith('/monitor-assets/') || !monitorFiles.has(name)) return next();
        res.setHeader('Content-Type', name.endsWith('.wasm') ? 'application/wasm' : name.endsWith('.onnx') ? 'application/octet-stream' : 'application/javascript');
        res.end(readFileSync(monitorFiles.get(name)));
      });
    },
    generateBundle() {
      for (const [name, path] of monitorFiles) this.emitFile({type: 'asset', fileName: 'monitor-assets/' + name, source: readFileSync(path)});
    },
  };
}

const proxy = {
  '^/(api-keys|tenants|second-cameras|exam-attempts|knowledge|demo-exams|exams|sessions|health|vlm|ws|metrics|capabilities|scalar|openapi\\.json)(/|$)': {
    target: 'http://127.0.0.1:8000',
    ws: true,
  },
};

export default defineConfig({
  base: './',
  plugins: [localMonitorAssets()],
  build: {rollupOptions: {input: {
    workspace: fileURLToPath(new URL('index.html', import.meta.url)),
    exam: fileURLToPath(new URL('exam.html', import.meta.url)),
    camera: fileURLToPath(new URL('camera.html', import.meta.url)),
  }}},
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy,
    fs: {allow: [fileURLToPath(new URL('.', import.meta.url))]},
  },
  preview: {host: '127.0.0.1', port: 4173, strictPort: true, proxy},
});
