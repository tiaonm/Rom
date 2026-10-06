# 超控项目 - API接口设计

## 1. API 概述

### 1.1 设计原则

- **RESTful风格**: 遵循REST架构风格，使用HTTP标准方法
- **统一响应格式**: 所有接口返回格式统一，便于前端处理
- **语义化命名**: URL路径使用语义化命名，便于理解
- **版本控制**: API版本通过URL路径管理，便于升级
- **安全性**: 内置认证、授权、限流等安全机制

### 1.2 技术栈

- **框架**: FastAPI
- **数据格式**: JSON
- **认证**: JWT Token
- **文档**: OpenAPI 3.0 / Swagger UI
- **测试**: pytest + httpx

### 1.3 基础响应格式

```json
{
  "code": 200,           // 状态码，200表示成功
  "message": "success",  // 状态描述
  "data": {},           // 响应数据
  "timestamp": "2024-01-01T00:00:00Z"  // 时间戳
}
```

## 2. 认证与授权接口

### 2.1 用户认证

#### POST /api/v1/auth/login
**说明**: 用户登录获取访问令牌

**请求体**:
```json
{
  "username": "admin",
  "password": "password123"
}
```

**响应**:
```json
{
  "code": 200,
  "message": "登录成功",
  "data": {
    "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
    "token_type": "Bearer",
    "expires_in": 3600,
    "user_info": {
      "user_id": "default",
      "username": "admin",
      "permissions": ["read", "write", "execute"]
    }
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

#### POST /api/v1/auth/logout
**说明**: 用户登出，令牌失效

**请求头**:
```
Authorization: Bearer <token>
```

**响应**:
```json
{
  "code": 200,
  "message": "登出成功",
  "data": null,
  "timestamp": "2024-01-01T00:00:00Z"
}
```

#### POST /api/v1/auth/refresh
**说明**: 刷新访问令牌

**请求体**:
```json
{
  "refresh_token": "refresh_token_string"
}
```

**响应**:
```json
{
  "code": 200,
  "message": "令牌刷新成功",
  "data": {
    "access_token": "new_access_token...",
    "token_type": "Bearer",
    "expires_in": 3600
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

## 3. AI对话接口

### 3.1 基础对话

#### POST /api/v1/chat/completions
**说明**: 发送消息给AI助手，获取回复

**请求体**:
```json
{
  "messages": [
    {
      "role": "user",
      "content": "帮我打开记事本"
    }
  ],
  "model": "llama-2-7b-chat",
  "temperature": 0.7,
  "max_tokens": 1000,
  "stream": false,
  "session_id": "session_uuid"
}
```

**响应**:
```json
{
  "code": 200,
  "message": "success",
  "data": {
    "id": "chatcmpl-123",
    "object": "chat.completion",
    "created": 1640995200,
    "model": "llama-2-7b-chat",
    "choices": [
      {
        "index": 0,
        "message": {
          "role": "assistant",
          "content": "好的，我现在为您打开记事本。"
        },
        "finish_reason": "stop"
      }
    ],
    "usage": {
      "prompt_tokens": 15,
      "completion_tokens": 12,
      "total_tokens": 27
    },
    "session_id": "session_uuid",
    "intent": "open_application",
    "entities": {
      "application": "notepad"
    }
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

#### POST /api/v1/chat/completions/stream
**说明**: 流式对话接口，支持实时返回

**请求体**: 同上，但`stream`字段必须为`true`

**响应**: Server-Sent Events (SSE)格式

```
data: {"type": "message_start", "message_id": "msg_123"}
data: {"type": "content_delta", "delta": "好的"}
data: {"type": "content_delta", "delta": "，"}
data: {"type": "content_delta", "delta": "我现在为您打开记事本"}
data: {"type": "message_end", "finish_reason": "stop"}
```

### 3.2 对话管理

#### GET /api/v1/chat/sessions
**说明**: 获取用户会话列表

**请求参数**:
- `page`: 页码，默认1
- `page_size`: 每页数量，默认20
- `start_date`: 开始日期，可选
- `end_date`: 结束日期，可选

**响应**:
```json
{
  "code": 200,
  "message": "success",
  "data": {
    "total": 100,
    "page": 1,
    "page_size": 20,
    "sessions": [
      {
        "session_id": "session_uuid_1",
        "title": "打开记事本",
        "created_at": "2024-01-01T00:00:00Z",
        "updated_at": "2024-01-01T00:05:00Z",
        "message_count": 5
      }
    ]
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

#### GET /api/v1/chat/sessions/{session_id}
**说明**: 获取指定会话的详细对话历史

**响应**:
```json
{
  "code": 200,
  "message": "success",
  "data": {
    "session_id": "session_uuid_1",
    "title": "打开记事本",
    "created_at": "2024-01-01T00:00:00Z",
    "updated_at": "2024-01-01T00:05:00Z",
    "messages": [
      {
        "id": 1,
        "role": "user",
        "content": "帮我打开记事本",
        "created_at": "2024-01-01T00:00:00Z"
      },
      {
        "id": 2,
        "role": "assistant",
        "content": "好的，我现在为您打开记事本。",
        "created_at": "2024-01-01T00:00:05Z"
      }
    ]
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

#### DELETE /api/v1/chat/sessions/{session_id}
**说明**: 删除指定会话

**响应**:
```json
{
  "code": 200,
  "message": "会话删除成功",
  "data": null,
  "timestamp": "2024-01-01T00:00:00Z"
}
```

## 4. 命令执行接口

### 4.1 系统命令执行

#### POST /api/v1/commands/execute
**说明**: 执行系统命令

**请求体**:
```json
{
  "command": "notepad.exe",
  "arguments": [],
  "working_directory": "C:\\",
  "timeout": 30000,
  "elevated": false,
  "session_id": "session_uuid"
}
```

**响应**:
```json
{
  "code": 200,
  "message": "命令执行成功",
  "data": {
    "command_id": "cmd_123",
    "status": "completed",
    "exit_code": 0,
    "stdout": "",
    "stderr": "",
    "execution_time": 1250,
    "process_id": 12345,
    "started_at": "2024-01-01T00:00:00Z",
    "completed_at": "2024-01-01T00:00:01Z"
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

#### GET /api/v1/commands/{command_id}/status
**说明**: 获取命令执行状态

**响应**:
```json
{
  "code": 200,
  "message": "success",
  "data": {
    "command_id": "cmd_123",
    "status": "running",
    "progress": 0.5,
    "execution_time": 5000,
    "started_at": "2024-01-01T00:00:00Z",
    "estimated_completion": "2024-01-01T00:00:10Z"
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

#### POST /api/v1/commands/{command_id}/cancel
**说明**: 取消正在执行的命令

**响应**:
```json
{
  "code": 200,
  "message": "命令已取消",
  "data": {
    "command_id": "cmd_123",
    "status": "cancelled",
    "cancelled_at": "2024-01-01T00:00:05Z"
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

### 4.2 应用程序控制

#### POST /api/v1/applications/launch
**说明**: 启动应用程序

**请求体**:
```json
{
  "app_path": "C:\\Program Files\\Notepad++\\notepad++.exe",
  "arguments": ["C:\\test.txt"],
  "window_mode": "normal",
  "session_id": "session_uuid"
}
```

**响应**:
```json
{
  "code": 200,
  "message": "应用程序启动成功",
  "data": {
    "process_id": 12345,
    "window_handle": "0x123456",
    "started_at": "2024-01-01T00:00:00Z",
    "app_info": {
      "name": "Notepad++",
      "version": "8.4.8",
      "window_title": "test.txt - Notepad++"
    }
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

#### POST /api/v1/applications/control
**说明**: 控制应用程序窗口

**请求体**:
```json
{
  "window_title": "test.txt - Notepad++",
  "actions": [
    {
      "type": "click",
      "target": {"x": 100, "y": 200},
      "button": "left"
    },
    {
      "type": "type",
      "text": "Hello World"
    },
    {
      "type": "hotkey",
      "keys": ["ctrl", "s"]
    }
  ],
  "session_id": "session_uuid"
}
```

**响应**:
```json
{
  "code": 200,
  "message": "窗口控制操作完成",
  "data": {
    "actions_completed": 3,
    "actions_failed": 0,
    "execution_time": 1500,
    "window_state": "normal"
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

### 4.3 文件操作

#### POST /api/v1/files/operations
**说明**: 执行文件操作

**请求体**:
```json
{
  "operations": [
    {
      "type": "create",
      "path": "C:\\temp\\test.txt",
      "content": "Hello World"
    },
    {
      "type": "copy",
      "source": "C:\\temp\\test.txt",
      "destination": "C:\\temp\\test_copy.txt"
    },
    {
      "type": "delete",
      "path": "C:\\temp\\test.txt"
    }
  ],
  "session_id": "session_uuid"
}
```

**响应**:
```json
{
  "code": 200,
  "message": "文件操作完成",
  "data": {
    "total_operations": 3,
    "successful_operations": 3,
    "failed_operations": 0,
    "results": [
      {
        "operation": "create",
        "path": "C:\\temp\\test.txt",
        "status": "success",
        "file_size": 11
      },
      {
        "operation": "copy",
        "source": "C:\\temp\\test.txt",
        "destination": "C:\\temp\\test_copy.txt",
        "status": "success"
      },
      {
        "operation": "delete",
        "path": "C:\\temp\\test.txt",
        "status": "success"
      }
    ]
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

## 5. 语音处理接口

### 5.1 语音识别

#### POST /api/v1/speech/transcribe
**说明**: 上传音频文件进行语音识别

**请求**: multipart/form-data
- `audio_file`: 音频文件
- `language`: 语言代码，默认"zh-CN"
- `model`: 模型类型，默认"vosk"

**响应**:
```json
{
  "code": 200,
  "message": "语音识别完成",
  "data": {
    "text": "帮我打开记事本",
    "confidence": 0.95,
    "language": "zh-CN",
    "duration": 3.5,
    "processing_time": 1200,
    "alternatives": [
      {
        "text": "帮我打开记事本",
        "confidence": 0.95
      },
      {
        "text": "帮我打开记事本吧",
        "confidence": 0.02
      }
    ]
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

#### WebSocket /api/v1/speech/stream
**说明**: 实时语音识别WebSocket接口

**消息格式**:
```json
{
  "type": "audio_chunk",
  "data": "base64_encoded_audio_data",
  "session_id": "session_uuid"
}
```

**响应格式**:
```json
{
  "type": "transcript",
  "text": "实时识别文本",
  "is_final": false,
  "confidence": 0.8
}
```

### 5.2 语音合成

#### POST /api/v1/speech/synthesize
**说明**: 文本转语音

**请求体**:
```json
{
  "text": "你好，我是超控助手",
  "voice": "xiaoxiao",
  "language": "zh-CN",
  "speed": 1.0,
  "pitch": 1.0,
  "format": "mp3"
}
```

**响应**: 音频文件流

## 6. 系统管理接口

### 6.1 配置管理

#### GET /api/v1/config
**说明**: 获取系统配置

**响应**:
```json
{
  "code": 200,
  "message": "success",
  "data": {
    "app_version": "1.0.0",
    "max_session_history": 1000,
    "auto_backup_enabled": true,
    "backup_retention_days": 30,
    "ai_settings": {
      "default_model": "llama-2-7b-chat",
      "temperature": 0.7,
      "max_tokens": 1000
    },
    "security_settings": {
      "max_file_upload_size": 10485760,
      "allowed_file_extensions": ["txt", "md", "json"]
    }
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

#### PUT /api/v1/config
**说明**: 更新系统配置

**请求体**:
```json
{
  "ai_settings": {
    "default_model": "mistral-7b-instruct",
    "temperature": 0.8
  },
  "security_settings": {
    "max_file_upload_size": 20971520
  }
}
```

### 6.2 模型管理

#### GET /api/v1/models
**说明**: 获取可用模型列表

**响应**:
```json
{
  "code": 200,
  "message": "success",
  "data": {
    "models": [
      {
        "model_id": "llama-2-7b-chat",
        "name": "Llama 2 7B Chat",
        "version": "2.0",
        "model_type": "llm",
        "file_size": 13421772800,
        "parameters_count": 7000000000,
        "quantization_type": "int8",
        "is_active": true,
        "is_downloaded": true,
        "performance_metrics": {
          "inference_time": 250,
          "memory_usage": 8192
        }
      }
    ]
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

#### POST /api/v1/models/{model_id}/activate
**说明**: 激活指定模型

**响应**:
```json
{
  "code": 200,
  "message": "模型激活成功",
  "data": {
    "model_id": "mistral-7b-instruct",
    "activated_at": "2024-01-01T00:00:00Z"
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

#### GET /api/v1/models/{model_id}/download
**说明**: 下载模型文件

**响应**: 文件流

### 6.3 用户偏好

#### GET /api/v1/user/preferences
**说明**: 获取用户偏好设置

**响应**:
```json
{
  "code": 200,
  "message": "success",
  "data": {
    "theme": "light",
    "language": "zh-CN",
    "voice_enabled": true,
    "voice_type": "xiaoxiao",
    "wake_word_enabled": true,
    "wake_word": "小超",
    "auto_update_enabled": true,
    "telemetry_enabled": false,
    "ui_preferences": {
      "font_size": 14,
      "window_width": 800,
      "window_height": 600
    }
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

#### PUT /api/v1/user/preferences
**说明**: 更新用户偏好设置

**请求体**:
```json
{
  "theme": "dark",
  "voice_enabled": false,
  "wake_word": "超控助手"
}
```

## 7. 自主学习接口

### 7.1 训练数据管理

#### GET /api/v1/training/data
**说明**: 获取训练数据

**请求参数**:
- `data_type`: 数据类型，可选
- `quality_score_min`: 最小质量分数，可选
- `page`: 页码，默认1
- `page_size`: 每页数量，默认20

**响应**:
```json
{
  "code": 200,
  "message": "success",
  "data": {
    "total": 500,
    "page": 1,
    "page_size": 20,
    "data": [
      {
        "data_id": "data_123",
        "data_type": "conversation",
        "input_content": "帮我打开记事本",
        "expected_output": "好的，我现在为您打开记事本。",
        "quality_score": 0.95,
        "is_labeled": true,
        "label_source": "user",
        "created_at": "2024-01-01T00:00:00Z"
      }
    ]
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

#### POST /api/v1/training/data/{data_id}/label
**说明**: 标注训练数据

**请求体**:
```json
{
  "expected_output": "修正后的期望输出",
  "quality_score": 0.98,
  "training_tags": ["系统操作", "应用程序控制"]
}
```

### 7.2 模型训练

#### POST /api/v1/training/start
**说明**: 启动模型训练

**请求体**:
```json
{
  "base_model_id": "llama-2-7b-chat",
  "training_type": "lora",
  "dataset_filter": {
    "data_type": ["conversation"],
    "quality_score_min": 0.8,
    "date_range": {
      "start": "2024-01-01",
      "end": "2024-01-31"
    }
  },
  "training_params": {
    "epochs": 3,
    "batch_size": 8,
    "learning_rate": 0.0002,
    "max_length": 512
  }
}
```

**响应**:
```json
{
  "code": 200,
  "message": "训练任务已启动",
  "data": {
    "training_id": "training_123",
    "status": "running",
    "estimated_duration": 7200,
    "started_at": "2024-01-01T00:00:00Z"
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

#### GET /api/v1/training/{training_id}/status
**说明**: 获取训练状态

**响应**:
```json
{
  "code": 200,
  "message": "success",
  "data": {
    "training_id": "training_123",
    "status": "completed",
    "progress": 1.0,
    "current_epoch": 3,
    "total_epochs": 3,
    "training_metrics": {
      "loss": 0.1234,
      "accuracy": 0.9567,
      "perplexity": 1.2345
    },
    "gpu_usage": {
      "gpu_0": {
        "memory_used": 8192,
        "memory_total": 16384,
        "utilization": 85
      }
    },
    "started_at": "2024-01-01T00:00:00Z",
    "completed_at": "2024-01-01T02:00:00Z"
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

#### POST /api/v1/training/{training_id}/deploy
**说明**: 部署训练完成的模型

**响应**:
```json
{
  "code": 200,
  "message": "模型部署成功",
  "data": {
    "training_id": "training_123",
    "new_model_id": "llama-2-7b-chat-finetuned-v1",
    "deployed_at": "2024-01-01T02:00:00Z",
    "model_performance": {
      "inference_time": 230,
      "accuracy_improvement": 0.05,
      "memory_usage": 8448
    }
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

## 8. 系统监控接口

### 8.1 系统状态

#### GET /api/v1/system/status
**说明**: 获取系统运行状态

**响应**:
```json
{
  "code": 200,
  "message": "success",
  "data": {
    "system_info": {
      "os": "Windows 11",
      "os_version": "22H2",
      "cpu_usage": 25.5,
      "memory_usage": {
        "total": 16384,
        "used": 8192,
        "free": 8192,
        "percentage": 50.0
      },
      "disk_usage": {
        "total": 1000000,
        "used": 500000,
        "free": 500000,
        "percentage": 50.0
      }
    },
    "service_status": {
      "api_server": "running",
      "ai_engine": "running",
      "speech_service": "running",
      "automation_service": "running"
    },
    "performance_metrics": {
      "avg_response_time": 150,
      "requests_per_minute": 60,
      "error_rate": 0.01
    },
    "uptime": 86400
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

### 8.2 日志查询

#### GET /api/v1/logs
**说明**: 查询系统日志

**请求参数**:
- `level`: 日志级别，可选
- `start_time`: 开始时间，可选
- `end_time`: 结束时间，可选
- `page`: 页码，默认1
- `page_size`: 每页数量，默认50

**响应**:
```json
{
  "code": 200,
  "message": "success",
  "data": {
    "total": 1000,
    "page": 1,
    "page_size": 50,
    "logs": [
      {
        "id": 1,
        "timestamp": "2024-01-01T00:00:00Z",
        "level": "INFO",
        "message": "API server started on port 8000",
        "source": "api_server",
        "details": {
          "port": 8000,
          "host": "0.0.0.0"
        }
      }
    ]
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

### 8.3 审计日志

#### GET /api/v1/audit/logs
**说明**: 查询审计日志

**请求参数**:
- `event_type`: 事件类型，可选
- `user_id`: 用户ID，可选
- `start_time`: 开始时间，可选
- `end_time`: 结束时间，可选
- `page`: 页码，默认1
- `page_size`: 每页数量，默认20

**响应**:
```json
{
  "code": 200,
  "message": "success",
  "data": {
    "total": 500,
    "page": 1,
    "page_size": 20,
    "logs": [
      {
        "log_id": "audit_123",
        "event_type": "command",
        "event_category": "system",
        "user_id": "default",
        "action": "Execute command: notepad.exe",
        "result": "success",
        "risk_level": 1,
        "created_at": "2024-01-01T00:00:00Z"
      }
    ]
  },
  "timestamp": "2024-01-01T00:00:00Z"
}
```

## 9. WebSocket 接口

### 9.1 实时对话

#### 连接: ws://localhost:8000/ws/chat/{session_id}

**消息格式**:
```json
{
  "type": "message",
  "content": "用户消息",
  "timestamp": "2024-01-01T00:00:00Z"
}
```

**响应格式**:
```json
{
  "type": "response",
  "content": "AI回复",
  "session_id": "session_uuid",
  "timestamp": "2024-01-01T00:00:00Z"
}
```

### 9.2 系统状态推送

#### 连接: ws://localhost:8000/ws/system/status

**推送格式**:
```json
{
  "type": "system_status",
  "data": {
    "cpu_usage": 30.5,
    "memory_usage": 55.0,
    "active_connections": 10,
    "timestamp": "2024-01-01T00:00:00Z"
  }
}
```

## 10. 错误码定义

| 状态码 | 说明 | 描述 |
|--------|------|------|
| 200 | 成功 | 请求成功处理 |
| 400 | 请求错误 | 请求参数错误或格式不正确 |
| 401 | 未授权 | 缺少或无效的认证信息 |
| 403 | 禁止访问 | 权限不足 |
| 404 | 资源不存在 | 请求的资源不存在 |
| 422 | 数据验证失败 | 请求数据验证失败 |
| 429 | 请求频率限制 | 请求过于频繁 |
| 500 | 服务器内部错误 | 服务器内部错误 |
| 503 | 服务不可用 | 服务暂时不可用 |

## 11. 限流与安全

### 11.1 限流策略

- **API限流**: 每分钟最多60次请求
- **WebSocket限流**: 每秒最多10条消息
- **文件上传限流**: 每分钟最多5次上传
- **命令执行限流**: 每分钟最多10次执行

### 11.2 安全措施

- **认证**: JWT Token认证
- **授权**: 基于角色的访问控制
- **输入验证**: 严格的参数验证和过滤
- **SQL注入防护**: 使用参数化查询
- **XSS防护**: 输出内容转义
- **CSRF防护**: CSRF Token验证
- **速率限制**: 基于IP的限流
- **审计日志**: 完整的操作审计记录

---

## 版本历史

| 版本 | 日期 | 作者 | 修改内容 |
|------|------|------|----------|
| 1.0.0 | 2024-01-01 | 超控团队 | 初始版本 |