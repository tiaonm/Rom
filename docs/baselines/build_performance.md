# 构建与性能基线盘点

记录日期：2026-08-31。

## 已建立的最小运行基线

- Windows / Python 3.12 环境中，真实后端启动、`/health` 探活并关闭的单次完整流程耗时约 1.723 秒。
- 该数字只用于发现数量级回退，不是正式性能指标；它包含 Python 进程创建和关闭时间。
- Git 压缩对象约 1.46 MiB，说明当前源码基线没有重新纳入历史打包二进制。
- 前端存在锁文件 `frontend/package-lock.json`，可用于可重复安装依赖。

## 尚未建立的基线

当前源码仓库按设计不包含以下可再生成产物：

- `frontend/desktop/backend/AstraCoreBackend/`
- `frontend/src-tauri/binaries/`
- `frontend/release/`
- `frontend/src-tauri/target/`

因此本轮没有虚构安装包大小或构建成功结论。以下指标仍需在专用 Windows 构建环境完成一次干净构建后记录：

- `npm ci`、Vite 前端构建、后端 sidecar 构建和安装包构建耗时。
- sidecar、Electron/Tauri 安装包的文件大小及 SHA-256。
- 干净安装、首次启动、升级安装和卸载结果。
- 安装后冷启动至 `/health`、界面可交互的耗时。
- 空闲内存、健康轮询下 CPU、典型聊天和文件整理任务的资源峰值。

## 下一次基线的最低验收输出

构建任务必须输出机器可读清单，至少包含：提交哈希、构建时间、工具版本、产物路径、字节数、SHA-256、安装冒烟结果和启动耗时。产物本身继续放在 GitHub Release 或构建制品中，不提交到普通 Git 历史。
