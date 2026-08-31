# 超控项目 (Chao-Kong)

一个本地化、前后端分离的智能助手系统，专门为Windows系统设计。

## 项目概述

超控项目是一个基于AI的智能助手系统，能够帮助用户完成Windows系统操作、应用程序控制、文件管理等功能。项目采用前后端分离架构，具有完整的安全沙箱机制。

## 功能特性

### 🎯 核心功能
- **智能对话**: 基于AI的自然语言交互
- **系统自动化**: Windows应用程序控制和系统操作
- **文件管理**: 安全的文件操作和系统监控
- **安全沙箱**: 进程隔离和权限控制
- **实时监控**: 系统状态和性能监控

### 🔧 技术栈
- **后端**: FastAPI + Python + SQLite
- **前端**: React + Ant Design
- **AI引擎**: 本地大语言模型推理
- **自动化**: pywinauto + Windows API
- **安全**: 进程隔离 + 命令白名单

## 快速开始

### 环境要求
- Python 3.8+
- Node.js 16+
- Windows 10/11

### 安装步骤

1. **克隆项目**
```bash
git clone <repository-url>
cd 超控项目
```

2. **安装后端依赖**
```bash
cd backend
pip install -r requirements.txt
```

3. **安装前端依赖**
```bash
cd ../frontend
npm install
```

4. **启动后端服务**
```bash
cd backend
python main.py
```
服务将在 http://localhost:32684启动

5. **启动前端应用**
```bash
cd frontend
npm start
```
应用将在 http://localhost:3000 启动

### 测试运行
```bash
# 在后端目录运行测试脚本
cd backend
.venv\Scripts\python.exe main.py
```

## 项目结构

```
超控项目/
├── backend/                 # 后端服务
│   ├── config.py           # 配置管理
│   ├── main.py             # 主程序入口
│   ├── run.py              # 测试启动脚本
│   ├── database/           # 数据访问层
│   ├── models/             # AI引擎模块
│   ├── services/           # 业务服务层
│   └── requirements.txt    # Python依赖
├── frontend/               # 前端应用
│   ├── src/
│   │   ├── App.js          # 主应用组件
│   │   ├── components/     # 前端组件
│   │   └── App.css         # 样式文件
│   └── package.json        # Node.js依赖
└── docs/                   # 设计文档
    ├── 核心架构设计.md
    ├── API接口设计.md
    ├── 安全沙箱设计.md
    └── ...
```

## API接口

### 基础接口
- `GET /` - 根路径健康检查
- `GET /health` - 服务状态检查

### AI对话接口
- `POST /api/v1/chat/completions` - AI对话生成

### 系统操作接口
- `POST /api/v1/commands/execute` - 执行系统命令
- `POST /api/v1/applications/launch` - 启动应用程序
- `GET /api/v1/system/status` - 获取系统状态

### 用户管理接口
- `GET /api/v1/user/preferences` - 获取用户偏好
- `PUT /api/v1/user/preferences` - 更新用户偏好

## 使用示例

### 1. 智能对话
```json
POST /api/v1/chat/completions
{
  "messages": [
    {"role": "user", "content": "帮我打开记事本"}
  ],
  "session_id": "test_session"
}
```

### 2. 执行命令
```json
POST /api/v1/commands/execute
{
  "command": "echo Hello World",
  "timeout": 30
}
```

### 3. 启动应用
```json
POST /api/v1/applications/launch
{
  "app_path": "notepad.exe",
  "arguments": []
}
```

## 安全特性

### 命令白名单
系统内置了安全的命令白名单机制，只允许执行预定义的命令：
- `notepad.exe`, `calc.exe`, `mspaint.exe`
- `explorer.exe`, `cmd.exe`, `powershell.exe`
- 系统内置命令：`echo`, `dir`, `cd` 等

### 文件安全
- 文件扩展名过滤
- 文件大小限制
- 系统路径保护

### 审计日志
所有操作都会被记录到审计日志中，便于安全监控和问题排查。

## 配置说明

### 后端配置
在 `backend/config.py` 中可以修改以下配置：

```python
# 服务配置
host = "0.0.0.0"
port = 32684
debug = True

# AI配置
default_model_path = "./data/models/llama-2-7b-chat"
max_tokens = 1000
temperature = 0.7

# 安全配置
sandbox_enabled = True
allowed_commands = ["notepad.exe", "calc.exe", ...]
max_file_upload_size = 10485760  # 10MB
```

### 前端配置
前端配置在 `frontend/package.json` 和组件中管理。

## 开发指南

### 添加新的AI意图
1. 在 `backend/models/ai_engine.py` 中扩展意图识别逻辑
2. 添加对应的响应生成方法
3. 更新前端快速操作按钮

### 添加新的系统操作
1. 在 `backend/services/windows_automation.py` 中实现新功能
2. 在安全沙箱中添加相应的安全检查
3. 创建对应的API接口

### 自定义前端组件
1. 在 `frontend/src/components/` 中创建新组件
2. 在 `App.js` 中注册新组件
3. 更新路由和菜单配置

## 故障排除

### 常见问题

1. **后端服务无法启动**
   - 检查Python依赖是否安装完整
   - 确认端口32684未被占用
   - 查看日志文件 `logs/app.log`

2. **前端无法连接后端**
   - 确认后端服务正在运行
   - 检查CORS配置
   - 验证网络连接

3. **命令执行失败**
   - 检查命令是否在白名单中
   - 确认文件路径和权限
   - 查看安全审计日志

### 日志查看
- 后端日志: `logs/app.log`
- 安全审计: 数据库中的 `audit_logs` 表
- 前端日志: 浏览器开发者工具

## 许可证

本项目采用 CC0 1.0 Universal 许可证。

## 贡献指南

欢迎提交Issue和Pull Request来改进这个项目。

## 联系方式

如有问题或建议，请通过以下方式联系：
- 项目Issue: [GitHub Issues]
- 邮箱: [项目维护者邮箱]

---

