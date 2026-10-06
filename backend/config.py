"""
超控项目 - 配置管理模块
负责加载和管理所有系统配置
包含数据库、AI引擎、安全沙箱、语音处理、训练等子配置类
"""

import os
import sys
from pathlib import Path
from typing import Dict, List, Optional

from pydantic_settings import BaseSettings  # BaseSettings 来自pydantic_settings
from pydantic import Field  # Field 来自pydantic核心库


def _runtime_data_directory() -> Path:
    """Return a writable data directory for development and packaged builds."""
    if getattr(sys, "frozen", False):
        # Program Files and an Electron resources directory are read-only for
        # ordinary users. Store mutable SQLite data under the current profile.
        local_app_data = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return local_app_data / "AstraCoreControl" / "data"
    return Path(__file__).resolve().parent / "data"


def _default_database_url() -> str:
    database_path = _runtime_data_directory() / "chao_kong.db"
    database_path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{database_path.as_posix()}"


class DatabaseConfig(BaseSettings):
    """数据库配置"""
    url: str = Field(default_factory=_default_database_url, description="数据库连接URL")
    echo: bool = Field(default=False, description="是否输出SQL日志")
    pool_size: int = Field(default=5, description="连接池大小")
    max_overflow: int = Field(default=10, description="最大溢出连接数")


class AIConfig(BaseSettings):
    """AI引擎配置"""
    default_model_path: str = Field(default="./data/models/llama-2-7b-chat", description="默认模型路径")
    model_cache_dir: str = Field(default="./data/models/cache", description="模型缓存目录")
    max_tokens: int = Field(default=1000, description="最大生成token数")
    temperature: float = Field(default=0.7, description="生成温度")
    top_p: float = Field(default=0.9, description="Top-p采样参数")
    device: str = Field(default="auto", description="推理设备 (auto/cpu/cuda)")


class DeepSeekConfig(BaseSettings):
    """DeepSeek API settings loaded from environment variables or .env."""
    api_key: Optional[str] = Field(default=None, description="DeepSeek API Key")
    base_url: str = Field(default="https://api.deepseek.com", description="DeepSeek API base URL")
    model: str = Field(default="deepseek-v4-flash", description="DeepSeek model name")
    timeout_seconds: int = Field(default=60, description="DeepSeek API request timeout")


class SecurityConfig(BaseSettings):
    """安全配置"""
    sandbox_enabled: bool = Field(default=True, description="是否启用沙箱")
    allowed_commands: List[str] = Field(
        default=[
            "notepad.exe", "calc.exe", "mspaint.exe", "explorer.exe",
            "chrome.exe", "msedge.exe", "winword.exe", "excel.exe", "powerpnt.exe",
            "qq.exe", "wechat.exe", "weixin.exe", "cloudmusic.exe", "hrsec.exe"
        ],
        description="允许执行的命令白名单"
    )
    max_file_upload_size: int = Field(default=10485760, description="最大文件上传大小(10MB)")
    allowed_file_extensions: List[str] = Field(
        default=["txt", "md", "json", "py", "js", "html", "css"],
        description="允许的文件扩展名"
    )


class SpeechConfig(BaseSettings):
    """语音处理配置"""
    stt_model_path: str = Field(default="./data/models/vosk-model", description="语音识别模型路径")
    tts_enabled: bool = Field(default=True, description="是否启用语音合成")
    wake_word: str = Field(default="小超", description="唤醒词")
    sample_rate: int = Field(default=16000, description="音频采样率")
    channels: int = Field(default=1, description="音频通道数")


class TrainingConfig(BaseSettings):
    """训练配置"""
    training_enabled: bool = Field(default=True, description="是否启用训练")
    max_training_data: int = Field(default=10000, description="最大训练数据量")
    auto_training_interval: int = Field(default=86400, description="自动训练间隔(秒)")
    min_quality_score: float = Field(default=0.8, description="最小质量分数")


class Settings(BaseSettings):
    """全局配置"""
    
    # 基础配置
    app_name: str = "超控智能助手"
    version: str = "1.0.1"
    # 本项目提供文件、应用启动和抓包等本机能力，默认绝不能暴露到局域网。
    # 如确有联调需求，开发者可显式通过环境变量覆盖，而不是让安装版默认监听全部网卡。
    debug: bool = Field(default=False, description="调试模式")
    host: str = Field(default="127.0.0.1", description="服务监听地址")
    port: int = Field(default=32684, description="服务监听端口")
    
    # 数据库配置
    database: DatabaseConfig = DatabaseConfig()
    
    # AI配置
    ai_config: AIConfig = AIConfig()
    deepseek: DeepSeekConfig = DeepSeekConfig()
    
    # 安全配置
    security_config: SecurityConfig = SecurityConfig()
    
    # 语音配置
    speech_config: SpeechConfig = SpeechConfig()
    
    # 训练配置
    training_config: TrainingConfig = TrainingConfig()
    
    # 计算属性
    @property
    def database_url(self) -> str:
        return self.database.url
    
    @property
    def default_model_path(self) -> str:
        return self.ai_config.default_model_path
    
    class Config:
        # 开发环境按配置模块定位，避免从项目根目录启动时丢失模型密钥。
        # 安装版仍从用户运行目录读取，不把开发机 .env 打包进安装文件。
        env_file = str(Path.cwd() / '.env' if getattr(sys, 'frozen', False) else Path(__file__).resolve().with_name('.env'))
        env_nested_delimiter = "__"


# 全局配置实例
settings = Settings()


def create_default_directories():
    """创建必要的目录结构"""
    directories = [
        "./data",
        "./data/models",
        "./data/models/cache", 
        "./data/config",
        "./data/logs",
        "./logs",
        "./static"
    ]
    
    for directory in directories:
        Path(directory).mkdir(parents=True, exist_ok=True)
        print(f"创建目录: {directory}")


def load_config_from_file(config_path: str = "./data/config/settings.json") -> Optional[Dict]:
    """从文件加载配置"""
    try:
        import json
        with open(config_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        print(f"配置文件不存在: {config_path}")
        return None
    except Exception as e:
        print(f"加载配置文件失败: {e}")
        return None


def save_config_to_file(config: Dict, config_path: str = "./data/config/settings.json"):
    """保存配置到文件"""
    try:
        import json
        with open(config_path, 'w', encoding='utf-8') as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
        print(f"配置已保存到: {config_path}")
    except Exception as e:
        print(f"保存配置文件失败: {e}")


if __name__ == "__main__":
    # 测试配置加载
    print("=== 超控项目配置测试 ===")
    print(f"应用名称: {settings.app_name}")
    print(f"版本: {settings.version}")
    print(f"调试模式: {settings.debug}")
    print(f"服务地址: {settings.host}:{settings.port}")
    print(f"数据库URL: {settings.database_url}")
    print(f"默认模型路径: {settings.default_model_path}")
    
    # 创建默认目录
    create_default_directories()
    print("目录结构创建完成")
