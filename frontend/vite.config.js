import { defineConfig, transformWithEsbuild } from 'vite';
import react from '@vitejs/plugin-react';

const transformLegacyJsx = {
  name: 'transform-legacy-jsx-files',
  enforce: 'pre',
  async transform(code, id) {
    if (!id.includes('/src/') || !id.endsWith('.js')) return null;
    return transformWithEsbuild(code, id, { loader: 'jsx', jsx: 'automatic' });
  },
};

export default defineConfig({
  base: './',
  plugins: [transformLegacyJsx, react()],
  server: {
    host: '127.0.0.1',
    port: 3000,
    strictPort: true,
    proxy: {
      '/api': 'http://127.0.0.1:32684',
    },
    watch: {
      // 打包后的 Electron/Tauri、Python 运行时和日志不属于前端源码；
      // 监听它们会显著拖慢 Windows 上的首次扫描和热更新。
      ignored: [
        '**/release/**',
        '**/desktop/backend/**',
        '**/src-tauri/target/**',
        '**/src-tauri/binaries/**',
        '**/installers/**',
        '**/logs/**',
      ],
    },
  },
  optimizeDeps: {
    // The repository includes packaged Electron/Tauri artifacts containing
    // unrelated HTML files. Only the actual Vite entry should be scanned.
    entries: ['index.html'],
    esbuildOptions: {
      loader: {
        '.js': 'jsx',
      },
    },
  },
  build: {
    outDir: 'build',
    emptyOutDir: true,
  },
});
