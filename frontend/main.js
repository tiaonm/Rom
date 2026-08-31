// Electron 主进程：负责启动本地 Python 服务并承载 React 界面。
const { app, BrowserWindow, dialog } = require('electron');
const { spawn } = require('child_process');
const http = require('http');
const path = require('path');
const fs = require('fs');

// Some Windows graphics drivers cannot start Electron's GPU subprocess.
// The control console is a management application, so stable software
// rendering is preferable to a window that exits before it is shown.
// Electron reads some GPU switches before the JavaScript main process is
// fully initialized. Relaunch once with command-line switches so the setting
// also works from the Start menu or when the executable is opened directly.
const gpuSafeModeMarker = '--astracore-gpu-safe-mode';
if (!process.argv.includes(gpuSafeModeMarker)) {
  app.relaunch({
    args: [
      ...process.argv.slice(1),
      gpuSafeModeMarker,
      '--disable-gpu',
      '--disable-gpu-compositing',
      '--in-process-gpu',
    ],
  });
  app.exit(0);
}
app.disableHardwareAcceleration();
app.commandLine.appendSwitch('disable-gpu');

let backendProcess = null;
let mainWindow = null;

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
    mainWindow.loadFile(path.join(__dirname, '../build/index.html')).catch((error) => {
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
    createWindow();
  } catch (error) {
    dialog.showErrorBox('启动失败', `${error.message}\n请检查后端虚拟环境是否完整。`);
    app.quit();
  }
});

app.on('window-all-closed', () => app.quit());
app.on('before-quit', () => {
  if (backendProcess && !backendProcess.killed) backendProcess.kill();
});
