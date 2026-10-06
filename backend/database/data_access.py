"""
超控项目 - 数据访问层
负责数据库操作、缓存管理和数据持久化
包含SQLAlchemy ORM模型定义（交互记录、用户偏好、模型信息、审计日志、训练数据、自动化任务等）
以及DataAccess主类，提供完整的CRUD操作接口
"""

import logging
import os
import re
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Any, Generator

from sqlalchemy import create_engine, Column, Integer, String, Text, DateTime, Float, Boolean, JSON, func
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker, Session

from config import settings

# 配置日志
logger = logging.getLogger(__name__)

# SQLAlchemy基础类
Base = declarative_base()
_chat_history_lock = threading.RLock()


class DeletedChatConversation(Base):
    """Content-free tombstone prevents late model replies recreating deleted chats."""
    __tablename__ = 'deleted_chat_conversations'
    conversation_id = Column(String(96), primary_key=True)
    deleted_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class Interaction(Base):
    """用户交互记录表"""
    __tablename__ = "interactions"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String(64), nullable=False, index=True)
    user_input = Column(Text, nullable=False)
    ai_response = Column(Text, nullable=False)
    intent = Column(String(100), nullable=True)
    entities = Column(JSON, nullable=True)
    quality_score = Column(Float, default=0.0)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class UserPreferences(Base):
    """用户偏好设置表"""
    __tablename__ = "user_preferences"
    
    user_id = Column(String(64), primary_key=True, default="default")
    theme = Column(String(20), default="light")
    language = Column(String(10), default="zh-CN")
    voice_enabled = Column(Boolean, default=True)
    voice_type = Column(String(50), default="xiaoxiao")
    wake_word_enabled = Column(Boolean, default=True)
    wake_word = Column(String(50), default="小超")
    auto_update_enabled = Column(Boolean, default=True)
    telemetry_enabled = Column(Boolean, default=False)
    ui_preferences = Column(JSON, default=dict)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ModelInfo(Base):
    """模型信息表"""
    __tablename__ = "model_info"
    
    model_id = Column(String(100), primary_key=True)
    name = Column(String(200), nullable=False)
    version = Column(String(50), nullable=False)
    model_type = Column(String(50), nullable=False)
    file_size = Column(Integer, nullable=False)
    parameters_count = Column(Integer, nullable=False)
    quantization_type = Column(String(20), nullable=True)
    is_active = Column(Boolean, default=False)
    is_downloaded = Column(Boolean, default=False)
    performance_metrics = Column(JSON, default=dict)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AuditLog(Base):
    """审计日志表。

    只保存操作类别、结果、时间和经过脱敏的技术元数据；业务代码不得把
    聊天正文、密码、密钥或上传文件内容写入该表。
    """
    __tablename__ = "audit_logs"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    event_type = Column(String(50), nullable=False)
    event_category = Column(String(50), nullable=False)
    user_id = Column(String(64), nullable=False)
    action = Column(Text, nullable=False)
    result = Column(String(20), nullable=False)
    risk_level = Column(Integer, default=1)
    details = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class TrainingData(Base):
    """训练数据表"""
    __tablename__ = "training_data"
    
    data_id = Column(String(64), primary_key=True)
    data_type = Column(String(50), nullable=False)
    input_content = Column(Text, nullable=False)
    expected_output = Column(Text, nullable=False)
    quality_score = Column(Float, default=0.0)
    is_labeled = Column(Boolean, default=False)
    label_source = Column(String(50), nullable=True)
    training_tags = Column(JSON, default=list)
    created_at = Column(DateTime, default=datetime.utcnow)


class SystemSetting(Base):
    """Persisted application settings."""
    __tablename__ = "system_settings"

    setting_id = Column(String(64), primary_key=True)
    data = Column(JSON, nullable=False, default=dict)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class KnowledgeDocument(Base):
    """A user-managed local knowledge note used as grounded chat context.

    The first version deliberately stores plain local notes instead of silently
    uploading data to a vector service.  A later embedding index can be added
    on top of this table without changing ownership or retention semantics.
    """
    __tablename__ = "knowledge_documents"

    document_id = Column(Integer, primary_key=True, autoincrement=True)
    title = Column(String(200), nullable=False)
    content = Column(Text, nullable=False)
    tags = Column(JSON, nullable=False, default=list)
    enabled = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AutomationTaskRecord(Base):
    """Persisted automation task definition."""
    __tablename__ = "automation_tasks"

    task_id = Column(Integer, primary_key=True, autoincrement=True)
    task_name = Column(String(200), nullable=False)
    actions = Column(JSON, nullable=False, default=list)
    cron = Column(String(100), nullable=False, default="* * * * *")
    status = Column(String(30), nullable=False, default="pending")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AutomationHistoryRecord(Base):
    """Persisted automation execution result."""
    __tablename__ = "automation_history"

    history_id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(Integer, nullable=False, index=True)
    task_name = Column(String(200), nullable=False)
    status = Column(String(30), nullable=False)
    message = Column(Text, nullable=True)
    execution_time = Column(Float, nullable=False, default=0.0)
    created_at = Column(DateTime, default=datetime.utcnow)


class SecurityEventRecord(Base):
    """Persistent, de-duplicated local security event.

    Evidence contains only investigation metadata (process, address, port,
    policy state or Windows event id).  Raw packet payloads are never stored.
    """
    __tablename__ = "security_events"

    event_id = Column(Integer, primary_key=True, autoincrement=True)
    event_key = Column(String(240), nullable=False, unique=True, index=True)
    category = Column(String(64), nullable=False)
    severity = Column(String(16), nullable=False, default="info")
    title = Column(String(240), nullable=False)
    description = Column(Text, nullable=False)
    status = Column(String(24), nullable=False, default="open")
    occurrences = Column(Integer, nullable=False, default=1)
    evidence = Column(JSON, nullable=False, default=dict)
    first_seen = Column(DateTime, default=datetime.utcnow)
    last_seen = Column(DateTime, default=datetime.utcnow)


class DataAccess:
    @staticmethod
    def _utc_isoformat(value: Optional[datetime]) -> Optional[str]:
        """Serialize database UTC timestamps with an explicit offset for clients."""
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()

    """数据访问层主类"""
    
    def __init__(self, db_url: str):
        """初始化数据库连接"""
        self.db_url = db_url
        
        # 添加日志验证配置
        logger.info(f"数据库URL: {db_url}")
        logger.info(f"数据库echo设置: {settings.database.echo}")
        logger.info(f"连接池大小: {settings.database.pool_size}")
        logger.info(f"最大溢出连接数: {settings.database.max_overflow}")
        
        # 检查数据库文件路径
        if db_url.startswith("sqlite:///"):
            db_path = db_url.replace("sqlite:///", "")
            logger.info(f"SQLite数据库路径: {db_path}")
            if not os.path.exists(os.path.dirname(db_path)):
                logger.warning(f"数据库目录不存在: {os.path.dirname(db_path)}")
        
        self.engine = create_engine(
            db_url,
            echo=settings.database.echo,
            pool_size=settings.database.pool_size,
            max_overflow=settings.database.max_overflow
        )
        self.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
        
        # 创建表
        self.create_tables()
        logger.info(f"数据访问层初始化完成，数据库: {db_url}")
    
    def create_tables(self):
        """创建数据库表"""
        try:
            Base.metadata.create_all(bind=self.engine)
            logger.info("数据库表创建完成")
        except Exception as e:
            logger.error(f"创建数据库表失败: {e}")
            raise
    
    @contextmanager
    def create_session(self) -> Generator[Session, None, None]:
        """创建数据库会话上下文管理器"""
        session = self.SessionLocal()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
    
    def execute_query(self, query: str, params: Dict = None) -> List[Dict]:
        """执行原始SQL查询"""
        try:
            with self.create_session() as session:
                result = session.execute(query, params or {})
                return [dict(row) for row in result]
        except Exception as e:
            logger.error(f"执行查询失败: {e}")
            raise
    
    def save_interaction(self, interaction_data: Dict) -> int:
        """保存用户交互记录"""
        try:
            with _chat_history_lock, self.create_session() as session:
                if session.get(DeletedChatConversation, interaction_data.get('session_id')):
                    return 0
                interaction = Interaction(
                    session_id=interaction_data.get("session_id"),
                    user_input=interaction_data.get("user_input"),
                    ai_response=interaction_data.get("ai_response"),
                    intent=interaction_data.get("intent"),
                    entities=interaction_data.get("entities"),
                    quality_score=interaction_data.get("quality_score", 0.0)
                )
                session.add(interaction)
                session.flush()
                interaction_id = interaction.id
                
                # 同时保存到训练数据
                if interaction_data.get("quality_score", 0.0) >= 0.8:  # 临时使用硬编码值，应该从配置中获取
                    self._save_training_data(interaction_data, session)
                
                logger.info(f"交互记录保存成功，ID: {interaction_id}")
                return interaction_id
        except Exception as e:
            logger.error(f"保存交互记录失败: {e}")
            raise
    
    def _save_training_data(self, interaction_data: Dict, session: Session):
        """保存训练数据"""
        training_data = TrainingData(
            data_id=f"data_{interaction_data.get('session_id')}_{datetime.utcnow().timestamp()}",
            data_type="conversation",
            input_content=interaction_data.get("user_input"),
            expected_output=interaction_data.get("ai_response"),
            quality_score=interaction_data.get("quality_score", 0.0),
            is_labeled=True,
            label_source="user",
            training_tags=interaction_data.get("entities", {}).get("tags", [])
        )
        session.add(training_data)
    
    def get_user_preferences(self, user_id: str = "default") -> Dict:
        """获取用户偏好设置"""
        try:
            with self.create_session() as session:
                preferences = session.query(UserPreferences).filter(
                    UserPreferences.user_id == user_id
                ).first()
                
                if preferences:
                    return {
                        "user_id": preferences.user_id,
                        "theme": preferences.theme,
                        "language": preferences.language,
                        "voice_enabled": preferences.voice_enabled,
                        "voice_type": preferences.voice_type,
                        "wake_word_enabled": preferences.wake_word_enabled,
                        "wake_word": preferences.wake_word,
                        "auto_update_enabled": preferences.auto_update_enabled,
                        "telemetry_enabled": preferences.telemetry_enabled,
                        "ui_preferences": preferences.ui_preferences or {}
                    }
                else:
                    # 返回默认设置
                    return {
                        "user_id": user_id,
                        "theme": "light",
                        "language": "zh-CN",
                        "voice_enabled": True,
                        "voice_type": "xiaoxiao",
                        "wake_word_enabled": True,
                        "wake_word": "小超",
                        "auto_update_enabled": True,
                        "telemetry_enabled": False,
                        "ui_preferences": {}
                    }
        except Exception as e:
            logger.error(f"获取用户偏好失败: {e}")
            return {}
    
    def update_user_preferences(self, user_id: str, preferences: Dict) -> bool:
        """更新用户偏好设置"""
        try:
            with self.create_session() as session:
                existing = session.query(UserPreferences).filter(
                    UserPreferences.user_id == user_id
                ).first()
                
                if existing:
                    # 更新现有记录
                    for key, value in preferences.items():
                        if hasattr(existing, key):
                            setattr(existing, key, value)
                    existing.updated_at = datetime.utcnow()
                else:
                    # 创建新记录
                    new_preferences = UserPreferences(
                        user_id=user_id,
                        **preferences
                    )
                    session.add(new_preferences)
                
                logger.info(f"用户偏好更新成功，用户ID: {user_id}")
                return True
        except Exception as e:
            logger.error(f"更新用户偏好失败: {e}")
            return False

    def get_settings(self, setting_id: str = "default") -> Dict:
        with self.create_session() as session:
            record = session.query(SystemSetting).filter(SystemSetting.setting_id == setting_id).first()
            return record.data if record else {}

    def save_settings(self, setting_id: str = "default", settings_data: Dict = None) -> bool:
        if settings_data is None:
            return False
        with self.create_session() as session:
            record = session.query(SystemSetting).filter(SystemSetting.setting_id == setting_id).first()
            if record:
                record.data = settings_data
                record.updated_at = datetime.utcnow()
            else:
                session.add(SystemSetting(setting_id=setting_id, data=settings_data))
        return True

    @staticmethod
    def _knowledge_to_dict(document: KnowledgeDocument, include_content: bool = True) -> Dict:
        data = {
            "document_id": document.document_id,
            "title": document.title,
            "tags": document.tags or [],
            "enabled": bool(document.enabled),
            "created_at": DataAccess._utc_isoformat(document.created_at),
            "updated_at": DataAccess._utc_isoformat(document.updated_at),
        }
        if include_content:
            data["content"] = document.content
        return data

    def create_knowledge_document(self, document_data: Dict) -> Dict:
        with self.create_session() as session:
            document = KnowledgeDocument(
                title=str(document_data["title"]).strip()[:200],
                content=str(document_data["content"]).strip(),
                tags=document_data.get("tags", []),
                enabled=bool(document_data.get("enabled", True)),
            )
            session.add(document)
            session.flush()
            return self._knowledge_to_dict(document)

    def list_knowledge_documents(self) -> List[Dict]:
        with self.create_session() as session:
            documents = session.query(KnowledgeDocument).order_by(KnowledgeDocument.updated_at.desc()).all()
            return [self._knowledge_to_dict(document, include_content=False) for document in documents]

    def delete_knowledge_document(self, document_id: int) -> bool:
        with self.create_session() as session:
            document = session.get(KnowledgeDocument, document_id)
            if not document:
                return False
            session.delete(document)
        return True

    def search_knowledge_documents(self, query: str, limit: int = 3) -> List[Dict]:
        """Small local keyword retriever; it does not contact any external service."""
        keywords = [word.lower() for word in re.findall(r"[A-Za-z0-9_]{2,}|[\u4e00-\u9fff]{2,}", query)]
        if not keywords:
            return []
        with self.create_session() as session:
            documents = session.query(KnowledgeDocument).filter(KnowledgeDocument.enabled.is_(True)).all()
            ranked = []
            for document in documents:
                haystack = f"{document.title}\n{document.content}\n{' '.join(document.tags or [])}".lower()
                score = sum(haystack.count(keyword) for keyword in keywords)
                if score:
                    ranked.append((score, document))
            ranked.sort(key=lambda item: (item[0], item[1].updated_at), reverse=True)
            return [self._knowledge_to_dict(document) for _, document in ranked[:max(1, min(limit, 5))]]

    @staticmethod
    def _task_to_dict(task: AutomationTaskRecord) -> Dict:
        return {
            "task_id": task.task_id,
            "task_name": task.task_name,
            "actions": task.actions or [],
            "cron": task.cron,
            "status": task.status,
            "created_at": DataAccess._utc_isoformat(task.created_at),
            "updated_at": DataAccess._utc_isoformat(task.updated_at),
        }

    def get_automation_tasks(self) -> List[Dict]:
        with self.create_session() as session:
            tasks = session.query(AutomationTaskRecord).order_by(AutomationTaskRecord.task_id.desc()).all()
            return [self._task_to_dict(task) for task in tasks]

    def get_automation_task(self, task_id: int) -> Optional[Dict]:
        with self.create_session() as session:
            task = session.get(AutomationTaskRecord, task_id)
            return self._task_to_dict(task) if task else None

    def create_automation_task(self, task_data: Dict) -> Dict:
        with self.create_session() as session:
            task = AutomationTaskRecord(
                task_name=task_data["task_name"],
                actions=task_data.get("actions", []),
                cron=task_data.get("cron", "* * * * *"),
                status=task_data.get("status", "pending"),
            )
            session.add(task)
            session.flush()
            return self._task_to_dict(task)

    def update_automation_task(self, task_id: int, task_data: Dict) -> bool:
        with self.create_session() as session:
            task = session.get(AutomationTaskRecord, task_id)
            if not task:
                return False
            for field in ("task_name", "actions", "cron", "status"):
                if field in task_data:
                    setattr(task, field, task_data[field])
            task.updated_at = datetime.utcnow()
        return True

    def delete_automation_task(self, task_id: int) -> bool:
        with self.create_session() as session:
            task = session.get(AutomationTaskRecord, task_id)
            if not task:
                return False
            session.delete(task)
        return True

    def save_automation_history(self, task_id: int, result: Dict) -> Dict:
        task = self.get_automation_task(task_id)
        if not task:
            raise ValueError(f"Automation task {task_id} does not exist")
        with self.create_session() as session:
            history = AutomationHistoryRecord(
                task_id=task_id,
                task_name=task["task_name"],
                status=result.get("status", "failed"),
                message=result.get("message"),
                execution_time=result.get("execution_time", 0),
            )
            session.add(history)
            session.flush()
            return {
                "history_id": history.history_id,
                "task_id": history.task_id,
                "task_name": history.task_name,
                "status": history.status,
                "message": history.message,
                "execution_time": history.execution_time,
                "created_at": self._utc_isoformat(history.created_at),
            }

    def get_automation_history(self, task_id: int = None, limit: int = None) -> List[Dict]:
        with self.create_session() as session:
            query = session.query(AutomationHistoryRecord)
            if task_id is not None:
                query = query.filter(AutomationHistoryRecord.task_id == task_id)
            query = query.order_by(AutomationHistoryRecord.history_id.desc())
            if limit is not None:
                query = query.limit(max(1, min(limit, 200)))
            records = query.all()
            return [{
                "history_id": record.history_id, "task_id": record.task_id,
                "task_name": record.task_name, "status": record.status,
                "message": record.message, "execution_time": record.execution_time,
                "created_at": self._utc_isoformat(record.created_at),
            } for record in records]

    def get_today_execution_count(self) -> int:
        today = datetime.utcnow().date()
        with self.create_session() as session:
            return session.query(AutomationHistoryRecord).filter(
                AutomationHistoryRecord.created_at >= datetime.combine(today, datetime.min.time())
            ).count()
    
    def update_model_metadata(self, model_info: Dict) -> bool:
        """更新模型元数据"""
        try:
            with self.create_session() as session:
                existing = session.query(ModelInfo).filter(
                    ModelInfo.model_id == model_info["model_id"]
                ).first()
                
                if existing:
                    # 更新现有记录
                    for key, value in model_info.items():
                        if hasattr(existing, key):
                            setattr(existing, key, value)
                    existing.updated_at = datetime.utcnow()
                else:
                    # 创建新记录
                    new_model = ModelInfo(**model_info)
                    session.add(new_model)
                
                logger.info(f"模型元数据更新成功，模型ID: {model_info['model_id']}")
                return True
        except Exception as e:
            logger.error(f"更新模型元数据失败: {e}")
            return False
    
    def get_interaction_history(self, session_id: str, limit: int = 50) -> List[Dict]:
        """获取交互历史"""
        try:
            with self.create_session() as session:
                interactions = session.query(Interaction).filter(
                    Interaction.session_id == session_id
                ).order_by(Interaction.created_at.desc()).limit(limit).all()
                
                return [
                    {
                        "id": interaction.id,
                        "session_id": interaction.session_id,
                        "user_input": interaction.user_input,
                        "ai_response": interaction.ai_response,
                        "intent": interaction.intent,
                        "entities": interaction.entities,
                        "quality_score": interaction.quality_score,
                        "created_at": interaction.created_at.isoformat()
                    }
                    for interaction in reversed(interactions)  # 按时间正序返回
                ]
        except Exception as e:
            logger.error(f"获取交互历史失败: {e}")
            return []
    
    def get_training_data(self, data_type: str = None, quality_score_min: float = 0.0) -> List[Dict]:
        """获取训练数据"""
        try:
            with self.create_session() as session:
                query = session.query(TrainingData).filter(
                    TrainingData.quality_score >= quality_score_min
                )
                
                if data_type:
                    query = query.filter(TrainingData.data_type == data_type)
                
                training_data = query.order_by(TrainingData.created_at.desc()).all()
                
                return [
                    {
                        "data_id": data.data_id,
                        "data_type": data.data_type,
                        "input_content": data.input_content,
                        "expected_output": data.expected_output,
                        "quality_score": data.quality_score,
                        "is_labeled": data.is_labeled,
                        "label_source": data.label_source,
                        "training_tags": data.training_tags,
                        "created_at": data.created_at.isoformat()
                    }
                    for data in training_data
                ]
        except Exception as e:
            logger.error(f"获取训练数据失败: {e}")
            return []
    
    def save_audit_log(self, audit_data: Dict) -> bool:
        """保存审计日志"""
        try:
            with self.create_session() as session:
                audit_log = AuditLog(
                    event_type=audit_data.get("event_type"),
                    event_category=audit_data.get("event_category"),
                    user_id=audit_data.get("user_id", "default"),
                    action=audit_data.get("action"),
                    result=audit_data.get("result"),
                    risk_level=audit_data.get("risk_level", 1),
                    details=audit_data.get("details")
                )
                session.add(audit_log)
                logger.info(f"审计日志保存成功，事件类型: {audit_data.get('event_type')}")
                return True
        except Exception as e:
            logger.error(f"保存审计日志失败: {e}")
            return False

    def get_audit_logs(self, limit: int = 100, days: Optional[int] = None, *, strict: bool = False) -> List[Dict]:
        """Return recent persistent audit events for the security dashboard."""
        try:
            with self.create_session() as session:
                query = session.query(AuditLog)
                if days is not None:
                    query = query.filter(AuditLog.created_at >= datetime.utcnow() - timedelta(days=days))
                records = query.order_by(AuditLog.id.desc()).limit(limit).all()
                return [{
                    "id": record.id,
                    "event_type": record.event_type,
                    "event_category": record.event_category,
                    "action": record.action,
                    "result": record.result,
                    "risk_level": record.risk_level,
                    "details": record.details or {},
                    "created_at": f"{record.created_at.isoformat()}Z" if record.created_at else None,
                } for record in records]
        except Exception as e:
            logger.error(f"获取审计日志失败: {e}")
            if strict:
                raise
            return []

    def list_chat_conversations(self, limit: int = 30) -> List[Dict]:
        """List local chat conversations without exposing their text content."""
        try:
            with self.create_session() as session:
                rows = session.query(
                    Interaction.session_id.label("conversation_id"),
                    func.max(Interaction.created_at).label("last_message_at"),
                    func.count(Interaction.id).label("message_count"),
                ).filter(Interaction.session_id.like("chat-%")).group_by(Interaction.session_id).order_by(func.max(Interaction.created_at).desc()).limit(limit).all()
                return [{"conversation_id": row.conversation_id, "last_message_at": self._utc_isoformat(row.last_message_at), "message_count": row.message_count} for row in rows]
        except Exception as exc:
            logger.error("读取聊天会话列表失败: %s", exc)
            return []

    def delete_chat_conversation(self, conversation_id: str) -> Dict:
        if not re.fullmatch(r'chat-[A-Za-z0-9_-]{8,80}', conversation_id):
            raise ValueError('invalid conversation id')
        with _chat_history_lock, self.create_session() as session:
            count = session.query(Interaction).filter(Interaction.session_id == conversation_id).delete(synchronize_session=False)
            # startswith(autoescape=True) prevents '_' in IDs becoming SQL wildcards.
            candidates = session.query(TrainingData.data_id).filter(
                TrainingData.data_type == 'conversation',
                TrainingData.data_id.startswith('data_' + conversation_id + '_', autoescape=True)
            ).all()
            exact = re.compile(re.escape('data_' + conversation_id + '_') + r'\d+(?:\.\d+)?')
            ids = [row.data_id for row in candidates if exact.fullmatch(row.data_id)]
            training_count = 0
            for index in range(0, len(ids), 500):
                training_count += session.query(TrainingData).filter(
                    TrainingData.data_id.in_(ids[index:index + 500])).delete(synchronize_session=False)
            if not session.get(DeletedChatConversation, conversation_id):
                session.add(DeletedChatConversation(conversation_id=conversation_id))
            return {'deleted_interactions': count, 'deleted_training_copies': training_count}

    @staticmethod
    def _security_event_to_dict(record: SecurityEventRecord) -> Dict[str, Any]:
        return {
            "id": record.event_id,
            "event_key": record.event_key,
            "category": record.category,
            "severity": record.severity,
            "title": record.title,
            "description": record.description,
            "status": record.status,
            "occurrences": record.occurrences,
            "evidence": record.evidence or {},
            "first_seen": DataAccess._utc_isoformat(record.first_seen),
            "last_seen": DataAccess._utc_isoformat(record.last_seen),
        }

    def upsert_security_event(self, event_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Create or refresh one de-duplicated event without retaining raw content."""
        event_key = str(event_data.get("event_key", "")).strip()
        if not event_key:
            return None
        now = datetime.utcnow()
        try:
            with self.create_session() as session:
                record = session.query(SecurityEventRecord).filter(SecurityEventRecord.event_key == event_key).one_or_none()
                if record:
                    # A dashboard refresh may happen every few seconds; count
                    # repeated observations at most once per minute. Avoid a
                    # SQLite write for every polling tick of the same signal.
                    if not record.last_seen or now - record.last_seen >= timedelta(minutes=1):
                        record.severity = event_data.get("severity", record.severity)
                        record.title = event_data.get("title", record.title)
                        record.description = event_data.get("description", record.description)
                        record.evidence = event_data.get("evidence", record.evidence)
                        record.occurrences += 1
                        record.last_seen = now
                else:
                    record = SecurityEventRecord(
                        event_key=event_key,
                        category=event_data.get("category", "system"),
                        severity=event_data.get("severity", "info"),
                        title=event_data.get("title", "安全事件"),
                        description=event_data.get("description", ""),
                        evidence=event_data.get("evidence", {}),
                        first_seen=now,
                        last_seen=now,
                    )
                    session.add(record)
                    session.flush()
                return self._security_event_to_dict(record)
        except Exception as exc:
            logger.error("保存安全事件失败: %s", exc)
            return None

    def get_security_events(self, limit: int = 100, status: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return newest local security events for the investigation center."""
        try:
            with self.create_session() as session:
                query = session.query(SecurityEventRecord)
                if status:
                    query = query.filter(SecurityEventRecord.status == status)
                records = query.order_by(SecurityEventRecord.last_seen.desc()).limit(limit).all()
                return [self._security_event_to_dict(record) for record in records]
        except Exception as exc:
            logger.error("读取安全事件失败: %s", exc)
            return []

    def update_security_event_status(self, event_id: int, status: str) -> Optional[Dict[str, Any]]:
        """Update an investigator-selected event state; only a small allowlist is accepted."""
        if status not in {"open", "acknowledged", "resolved", "ignored"}:
            return None
        try:
            with self.create_session() as session:
                record = session.query(SecurityEventRecord).filter(SecurityEventRecord.event_id == event_id).one_or_none()
                if not record:
                    return None
                record.status = status
                record.last_seen = datetime.utcnow()
                session.flush()
                return self._security_event_to_dict(record)
        except Exception as exc:
            logger.error("更新安全事件状态失败: %s", exc)
            return None

    def delete_processed_security_events(self) -> int:
        """Delete only user-closed incident summaries, never active events."""
        try:
            with self.create_session() as session:
                return session.query(SecurityEventRecord).filter(
                    SecurityEventRecord.status.in_({"resolved", "ignored"})
                ).delete(synchronize_session=False)
        except Exception as exc:
            logger.error("Processed security-event cleanup failed: %s", exc)
            return 0

    def delete_audit_logs(self, days: int) -> int:
        """删除指定“最近时间范围”内的审计记录，调用前必须由前端二次确认。"""
        with self.create_session() as session:
            threshold = datetime.utcnow() - timedelta(days=days)
            return session.query(AuditLog).filter(AuditLog.created_at >= threshold).delete(synchronize_session=False)

    def get_storage_counts(self) -> Dict[str, int]:
        """Return lightweight counts used by the local storage dashboard."""
        with self.create_session() as session:
            return {
                "audit_logs": session.query(AuditLog).count(),
                "automation_history": session.query(AutomationHistoryRecord).count(),
                "automation_tasks": session.query(AutomationTaskRecord).count(),
                "security_events": session.query(SecurityEventRecord).count(),
                "active_security_events": session.query(SecurityEventRecord).filter(
                    SecurityEventRecord.status.in_({"open", "acknowledged"})
                ).count(),
            }

    def purge_history_before(self, cutoff: datetime) -> Dict[str, int]:
        """Delete expired audit and execution-history records, never task definitions."""
        with self.create_session() as session:
            audit_logs = session.query(AuditLog).filter(AuditLog.created_at < cutoff).delete(synchronize_session=False)
            automation_history = session.query(AutomationHistoryRecord).filter(
                AutomationHistoryRecord.created_at < cutoff
            ).delete(synchronize_session=False)
            security_events = session.query(SecurityEventRecord).filter(
                SecurityEventRecord.status.in_({"resolved", "ignored"}),
                SecurityEventRecord.last_seen < cutoff,
            ).delete(synchronize_session=False)
            return {
                "audit_logs": audit_logs,
                "automation_history": automation_history,
                "security_events": security_events,
            }

    def vacuum_sqlite(self) -> None:
        """Reclaim pages left behind after a cleanup when SQLite is in use."""
        if self.db_url.startswith("sqlite:///"):
            with self.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                connection.exec_driver_sql("VACUUM")
    
    def close(self):
        """关闭数据库连接"""
        if self.engine:
            self.engine.dispose()
            logger.info("数据库连接已关闭")


if __name__ == "__main__":
    # 测试数据访问层
    data_access = DataAccess(settings.database_url)
    
    # 测试保存交互记录
    test_interaction = {
        "session_id": "test_session_123",
        "user_input": "帮我打开记事本",
        "ai_response": "好的，我现在为您打开记事本。",
        "intent": "open_application",
        "entities": {"application": "notepad"},
        "quality_score": 0.95
    }
    
    interaction_id = data_access.save_interaction(test_interaction)
    print(f"交互记录保存成功，ID: {interaction_id}")
    
    # 测试获取用户偏好
    preferences = data_access.get_user_preferences()
    print(f"用户偏好: {preferences}")
    
    # 测试获取交互历史
    history = data_access.get_interaction_history("test_session_123")
    print(f"交互历史: {len(history)} 条记录")
