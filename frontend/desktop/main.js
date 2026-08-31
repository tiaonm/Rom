// Electron 主进程：负责启动本地 Python 服务并承载 React 界面。
const { app, BrowserWindow, dialog } = require('electron');
const { spawn } = require('child_process');
const http = require('http');
const path = require('path');
const fs = require('fs');

// Some Windows graphics drivers cannot start Electron's GPU subprocess.
// The control console is a management application, so stable software
// rendering is preferable to a window that exits before it is shown.
app.disableHardwareAcceleration();
app.commandLine.appendSwitch('disable-gpu');
// Some Windows drivers still start a separate GPU compositor even after
// hardware acceleration is disabled. Keep every rendering stage in software
// so a GPU-process crash cannot take down the desktop window at launch.
app.commandLine.appendSwitch('disable-gpu-compositing');
app.commandLine.appendSwitch('disable-gpu-shader-disk-cache');
app.commandLine.appendSwitch('use-angle', 'swiftshader');
app.commandLine.appendSwitch('disable-features', 'CalculateNativeWinOcclusion');

let backendProcess = null;
let mainWindow = null;
let frontendServer = null;
const desktopFrontendPort = 32685;

// Keep a compact local diagnostic trail for packaged builds. It records only
// renderer loading errors and helps distinguish a blank page from a backend
// startup failure without exposing user content.
function writeDesktopDiagnostic(message) {
  try {
    const diagnosticPath = path.join(app.getPath('userData'), 'desktop-renderer.log');
    fs.appendFileSync(diagnosticPath, `[${new Date().toISOString()}] ${message}\n`, 'utf8');
  } catch (_) {
    // Diagnostics must never prevent the control console from starting.
  }
}

const backendDirectory = path.resolve(__dirname, '../../backend');
const backendPython = path.join(backendDirectory, '.venv', 'Scripts', 'python.exe');
const packagedBackend = path.join(process.resourcesPath, 'backend', 'AstraCoreBackend', 'AstraCoreBackend.exe');

function waitForBackend(attempt = 0) {
  return new Promise((resolve, reject) => {
    const request = http.get('http://127.0.0.1:32684/health', (response) => {
      response.resume();
      if (response.statusCode === 200) resolve();
      else reject(new Error(`后端状态异常：${response.statusCode}`));
    });
    request.on('error', () => {
      if (attempt >= 40) return reject(new Error('本地后端启动超时'));
      setTimeout(() => waitForBackend(attempt + 1).then(resolve).catch(reject), 500);
    });
    request.setTimeout(1000, () => request.destroy());
  });
}

function startBackend() {
  // 开发版使用项目虚拟环境；安装版使用随安装包携带的独立后端。
  const command = app.isPackaged ? packagedBackend : backendPython;
  const args = app.isPackaged ? [] : ['-m', 'uvicorn', 'main:app', '--host', '127.0.0.1', '--port', '32684'];
  backendProcess = spawn(command, args, {
    cwd: app.isPackaged ? path.dirname(packagedBackend) : backendDirectory,
    windowsHide: true,
    stdio: 'ignore',
  });
  backendProcess.on('error', (error) => dialog.showErrorBox('无法启动本地服务', error.message));
}

// Serving the packaged React files through the loopback interface avoids
// file:// renderer quirks on some Windows installations. The server listens
// only on 127.0.0.1 and never exposes the interface to the local network.
function startPackagedFrontendServer() {
  if (!app.isPackaged || frontendServer) return Promise.resolve();

  const buildDirectory = path.resolve(__dirname, '../build');
  const contentTypes = {
    '.css': 'text/css; charset=utf-8',
    '.html': 'text/html; charset=utf-8',
    '.ico': 'image/x-icon',
    '.js': 'text/javascript; charset=utf-8',
    '.json': 'application/json; charset=utf-8',
    '.map': 'application/json; charset=utf-8',
    '.png': 'image/png',
    '.svg': 'image/svg+xml',
  };

  return new Promise((resolve, reject) => {
    frontendServer = http.createServer((request, response) => {
      const requestPath = decodeURIComponent(new URL(request.url, 'http://127.0.0.1').pathname);
      const relativePath = requestPath === '/' ? 'index.html' : requestPath.replace(/^[/\\]+/, '');
      const targetPath = path.resolve(buildDirectory, relativePath);
      if (targetPath !== buildDirectory && !targetPath.startsWith(`${buildDirectory}${path.sep}`)) {
        response.writeHead(403).end();
        return;
      }
      fs.readFile(targetPath, (error, content) => {
        if (error) {
          response.writeHead(error.code === 'ENOENT' ? 404 : 500).end();
          return;
        }
        response.writeHead(200, {
          'Cache-Control': 'no-store',
          'Content-Type': contentTypes[path.extname(targetPath).toLowerCase()] || 'application/octet-stream',
        });
        response.end(content);
      });
    });
    frontendServer.once('error', reject);
    frontendServer.listen(desktopFrontendPort, '127.0.0.1', () => {
      frontendServer.off('error', reject);
      resolve();
    });
  });
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1440,
    height: 920,
    minWidth: 1080,
    minHeight: 720,
    title: '星枢智控',
    autoHideMenuBar: true,
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
  });
  mainWindow.webContents.on('did-fail-load', (_event, code, description, url) => {
    writeDesktopDiagnostic(`load failed (${code}): ${description}; ${url}`);
  });
  mainWindow.webContents.on('console-message', (_event, level, message, line, sourceId) => {
    if (level >= 2) writeDesktopDiagnostic(`renderer console (${level}) ${sourceId}:${line} ${message}`);
  });
  mainWindow.webContents.on('render-process-gone', (_event, details) => {
    writeDesktopDiagnostic(`renderer process gone: ${JSON.stringify(details)}`);
  });
  mainWindow.webContents.on('did-finish-load', async () => {
    try {
      const rootState = await mainWindow.webContents.executeJavaScript(
        "JSON.stringify({ title: document.title, rootLength: document.getElementById('root')?.innerHTML.length || 0 })"
      );
      writeDesktopDiagnostic(`page finished loading: ${rootState}`);
    } catch (error) {
      writeDesktopDiagnostic(`renderer inspection failed: ${error.message}`);
    }
  });
  // 安装版直接加载内置的 React 构建产物；开发版继续使用本地热更新服务。
  if (app.isPackaged) {
    mainWindow.loadURL(`http://127.0.0.1:${desktopFrontendPort}/`).catch((error) => {
      writeDesktopDiagnostic(`loadFile rejected: ${error.message}`);
    });
  } else {
    mainWindow.loadURL('http://localhost:3000');
  }
}

app.whenReady().then(async () => {
  startBackend();
  try {
      await waitForBackend();
      await startPackagedFrontendServer();
      createWindow();
  } catch (error) {
    dialog.showErrorBox('启动失败', `${error.message}\n请检查后端虚拟环境是否完整。`);
    app.quit();
  }
});

app.on('window-all-closed', () => app.quit());
  app.on('before-quit', () => {
    if (backendProcess && !backendProcess.killed) backendProcess.kill();
    if (frontendServer) frontendServer.close();
  });
