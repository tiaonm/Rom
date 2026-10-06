# 原生 Python Runner 阶段契约

## 目标

把“模拟执行”与“正式真实测试”明确分开：真实后端只执行任务副本中的固定 Python `unittest` 测试，并返回可审计的证据包。

## 调用链

```text
报告/代码草案
  → 用户确认
  → 独立任务副本
  → ExecutionManifest
  → Runner Broker
  → AppContainerPythonBackend
  → PythonRunnerVerifier
  → Evidence Package
```

## 不变量

1. 原项目在执行前后都必须匹配来源哈希。
2. 清单中的文件集合、每个文件哈希、可修改列表和测试入口不可在 Runner 内被模型改变。
3. 只能使用项目中已有的 Python 文件；测试文件必须存在且不可被草案修改。
4. 网络、宿主路径、密钥、任意子进程、依赖安装和原项目写回均默认拒绝。
5. 取消、超时、输出溢出或清理失败都不是成功；失败现场保留，禁止自动重放。
6. 只有 verifier 通过、证据包完整且用户再次确认，未来才允许进入独立合并动作。

## 普通用户设备的降级行为

设备没有 Hyper-V、Windows Sandbox 或可用 WSL2 时，若系统支持 AppContainer/LPAC 且随应用安装的 Runner 资产完整，则使用本后端；否则保持 fail-closed，显示“当前设备不具备可用真实执行后端”，只允许分析、生成草案或模拟演练，不执行主机代码。

## 当前验收

合成项目已在当前 Windows 环境完成真实 LPAC 执行：7 项边界/单元检查通过，验证了宿主读取、工作目录写入、网络 socket、子进程创建均被拒绝，并确认 Job、AppContainer Profile 和输出清理完成。该验收不替代发布前的干净机器和普通用户安装测试。
