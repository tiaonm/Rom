# 星枢智控 Tauri 桌面版

项目桌面端已由 Electron 迁移至 Tauri。React 仍负责界面，FastAPI/Python 后端会作为本地 sidecar 随应用启动，SQLite 数据仍保存在用户的本地应用数据目录。

## 普通使用者安装

运行以下安装程序并按向导安装即可：

`frontend/src-tauri/target/release/bundle/nsis/星枢智控_1.0.1_x64-setup.exe`

安装后的程序不需要单独运行 Python、Node.js、`npm start` 或 Docker。首次启动时，Windows 需要具备 WebView2 运行时（Windows 10/11 通常已内置）。

## 开发模式

在 `frontend` 目录执行：

```powershell
npm install
npm run tauri:dev
```

首次配置开发环境还需要安装 Rust 的 stable MSVC 工具链和 Visual Studio C++ Build Tools。重新打开终端后，`cargo --version` 应能正常输出版本号。

## 生成安装包

在 `frontend` 目录执行：

```powershell
npm run tauri:build
```

生成的 NSIS 安装包位于：

`src-tauri/target/release/bundle/nsis/`

## 启动结构

1. Tauri 使用系统 WebView2 加载 React 的生产构建。
2. Tauri 自动启动内置的 FastAPI sidecar。
3. 前端通过本机 `http://127.0.0.1:32684` 调用后端。
4. 关闭主窗口时，sidecar 会一并退出。

`%LOCALAPPDATA%\AstraCoreControl\tauri-startup.log` 会记录桌面端的启动诊断信息，便于排查本地启动异常。
