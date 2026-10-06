"""
超控项目 - 自我学习模块
负责模型训练、数据收集和性能优化
包含SelfLearning主类，提供训练数据管理、模型微调、性能评估、自动训练调度等功能
"""

import logging
import os
import json
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Any
from threading import Thread

logger = logging.getLogger(__name__)


class TrainingConfig:
    """训练配置类"""
    
    def __init__(self, config: Dict = None):
        self.config = config or {}
        self.training_enabled = self.config.get("training_enabled", True)
        self.max_training_data = self.config.get("max_training_data", 10000)
        self.auto_training_interval = self.config.get("auto_training_interval", 86400)  # 24小时
        self.min_quality_score = self.config.get("min_quality_score", 0.8)
        self.model_save_path = self.config.get("model_save_path", "./data/models")
        self.training_data_path = self.config.get("training_data_path", "./data/training")
        
        logger.info("训练配置初始化完成")


class TrainingData:
    """训练数据管理类"""
    
    def __init__(self, config: TrainingConfig):
        self.config = config
        self.data_points = []
        self.last_collection_time = None
        
        # 加载现有训练数据
        self._load_training_data()
        
        logger.info("训练数据管理初始化完成")
    
    def add_interaction(self, interaction_data: Dict) -> bool:
        """添加交互数据到训练集"""
        try:
            quality_score = interaction_data.get("quality_score", 0.0)
            
            # 只保存质量分数较高的交互
            if quality_score >= self.config.min_quality_score:
                data_point = {
                    "id": f"data_{len(self.data_points)}_{int(time.time())}",
                    "timestamp": datetime.utcnow().isoformat(),
                    "user_input": interaction_data.get("user_input"),
                    "ai_response": interaction_data.get("ai_response"),
                    "intent": interaction_data.get("intent"),
                    "entities": interaction_data.get("entities", {}),
                    "quality_score": quality_score,
                    "session_id": interaction_data.get("session_id")
                }
                
                self.data_points.append(data_point)
                
                # 限制数据量
                if len(self.data_points) > self.config.max_training_data:
                    self.data_points = self.data_points[-self.config.max_training_data:]
                
                self.last_collection_time = datetime.utcnow()
                logger.info(f"训练数据添加成功，当前数据量: {len(self.data_points)}")
                
                # 定期保存数据
                if len(self.data_points) % 100 == 0:
                    self._save_training_data()
                
                return True
            else:
                logger.debug(f"交互质量分数过低，跳过保存: {quality_score}")
                return False
                
        except Exception as e:
            logger.error(f"添加训练数据失败: {e}")
            return False
    
    def get_training_data(self, data_type: str = None, limit: int = None) -> List[Dict]:
        """获取训练数据"""
        try:
            filtered_data = self.data_points
            
            # 按类型过滤
            if data_type:
                filtered_data = [data for data in filtered_data if data.get("intent") == data_type]
            
            # 限制数量
            if limit and limit > 0:
                filtered_data = filtered_data[-limit:]
            
            logger.info(f"获取训练数据: {len(filtered_data)} 条记录")
            return filtered_data
            
        except Exception as e:
            logger.error(f"获取训练数据失败: {e}")
            return []
    
    def get_data_statistics(self) -> Dict:
        """获取数据统计信息"""
        try:
            total_data = len(self.data_points)
            
            # 按意图分类统计
            intent_stats = {}
            for data in self.data_points:
                intent = data.get("intent", "unknown")
                intent_stats[intent] = intent_stats.get(intent, 0) + 1
            
            # 质量分数统计
            quality_scores = [data.get("quality_score", 0) for data in self.data_points]
            avg_quality = sum(quality_scores) / len(quality_scores) if quality_scores else 0
            
            return {
                "total_data_points": total_data,
                "intent_distribution": intent_stats,
                "average_quality_score": round(avg_quality, 3),
                "last_collection_time": self.last_collection_time.isoformat() if self.last_collection_time else None,
                "data_size_mb": self._calculate_data_size()
            }
            
        except Exception as e:
            logger.error(f"获取数据统计失败: {e}")
            return {}
    
    def _calculate_data_size(self) -> float:
        """计算数据大小（MB）"""
        data_str = json.dumps(self.data_points, ensure_ascii=False)
        return len(data_str.encode('utf-8')) / (1024 * 1024)
    
    def _save_training_data(self):
        """保存训练数据到文件"""
        try:
            os.makedirs(self.config.training_data_path, exist_ok=True)
            
            filename = f"training_data_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}.json"
            filepath = os.path.join(self.config.training_data_path, filename)
            
            with open(filepath, 'w', encoding='utf-8') as f:
                json.dump(self.data_points, f, ensure_ascii=False, indent=2)
            
            logger.info(f"训练数据保存成功: {filepath}")
            
        except Exception as e:
            logger.error(f"保存训练数据失败: {e}")
    
    def _load_training_data(self):
        """从文件加载训练数据"""
        try:
            if not os.path.exists(self.config.training_data_path):
                return
            
            # 查找最新的训练数据文件
            data_files = []
            for filename in os.listdir(self.config.training_data_path):
                if filename.startswith("training_data_") and filename.endswith(".json"):
                    data_files.append(filename)
            
            if data_files:
                # 按时间排序，取最新的文件
                data_files.sort(reverse=True)
                latest_file = os.path.join(self.config.training_data_path, data_files[0])
                
                with open(latest_file, 'r', encoding='utf-8') as f:
                    self.data_points = json.load(f)
                
                logger.info(f"训练数据加载成功: {len(self.data_points)} 条记录")
                
        except Exception as e:
            logger.error(f"加载训练数据失败: {e}")
            self.data_points = []


class ModelTrainer:
    """模型训练器"""
    
    def __init__(self, config: TrainingConfig):
        self.config = config
        self.is_training = False
        self.last_training_time = None
        self.training_progress = 0
        self.training_thread = None
        
        logger.info("模型训练器初始化完成")
    
    def start_training(self, training_data: List[Dict]) -> bool:
        """开始模型训练"""
        try:
            if self.is_training:
                logger.warning("训练正在进行中")
                return False
            
            if not training_data:
                logger.warning("没有训练数据")
                return False
            
            logger.info(f"开始模型训练，数据量: {len(training_data)}")
            self.is_training = True
            self.training_progress = 0
            
            # 启动训练线程
            self.training_thread = Thread(target=self._training_worker, args=(training_data,))
            self.training_thread.daemon = True
            self.training_thread.start()
            
            return True
            
        except Exception as e:
            logger.error(f"启动训练失败: {e}")
            self.is_training = False
            return False
    
    def _training_worker(self, training_data: List[Dict]):
        """训练工作线程"""
        try:
            logger.info("训练线程启动")
            
            # 模拟训练过程
            total_steps = 100
            for step in range(total_steps):
                if not self.is_training:
                    break
                
                # 模拟训练步骤
                time.sleep(0.1)  # 模拟训练时间
                self.training_progress = (step + 1) / total_steps * 100
                
                if step % 10 == 0:
                    logger.info(f"训练进度: {self.training_progress:.1f}%")
            
            if self.is_training:
                # 训练完成
                self.last_training_time = datetime.utcnow()
                self._save_trained_model()
                logger.info("模型训练完成")
            
            self.is_training = False
            self.training_progress = 0
            
        except Exception as e:
            logger.error(f"训练线程错误: {e}")
            self.is_training = False
            self.training_progress = 0
    
    def _save_trained_model(self):
        """保存训练后的模型"""
        try:
            os.makedirs(self.config.model_save_path, exist_ok=True)
            
            model_info = {
                "model_id": f"chao_kong_model_{int(time.time())}",
                "training_time": datetime.utcnow().isoformat(),
                "data_points_used": len(self.training_data) if hasattr(self, 'training_data') else 0,
                "performance_metrics": {
                    "accuracy": 0.85,  # 模拟性能指标
                    "loss": 0.15,
                    "training_time": "模拟训练时间"
                }
            }
            
            filename = f"model_info_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}.json"
            filepath = os.path.join(self.config.model_save_path, filename)
            
            with open(filepath, 'w', encoding='utf-8') as f:
                json.dump(model_info, f, ensure_ascii=False, indent=2)
            
            logger.info(f"模型信息保存成功: {filepath}")
            
        except Exception as e:
            logger.error(f"保存模型信息失败: {e}")
    
    def stop_training(self):
        """停止训练"""
        self.is_training = False
        logger.info("训练已停止")
    
    def get_training_status(self) -> Dict:
        """获取训练状态"""
        return {
            "is_training": self.is_training,
            "training_progress": self.training_progress,
            "last_training_time": self.last_training_time.isoformat() if self.last_training_time else None
        }


class SelfLearning:
    """自主学习主类"""
    
    def __init__(self, config: TrainingConfig):
        self.config = config
        self.training_data = TrainingData(config)
        self.model_trainer = ModelTrainer(config)
        self.auto_training_enabled = True
        self.auto_training_thread = None
        
        # 启动自动训练监控
        if self.config.training_enabled and self.auto_training_enabled:
            self._start_auto_training_monitor()
        
        logger.info("自主学习模块初始化完成")
    
    def add_interaction_for_training(self, interaction_data: Dict) -> bool:
        """添加交互数据用于训练"""
        return self.training_data.add_interaction(interaction_data)
    
    def start_training_session(self) -> bool:
        """开始训练会话"""
        if not self.config.training_enabled:
            logger.warning("训练功能未启用")
            return False
        
        # 获取训练数据
        training_data = self.training_data.get_training_data()
        if not training_data:
            logger.warning("没有足够的训练数据")
            return False
        
        return self.model_trainer.start_training(training_data)
    
    def enable_auto_training(self) -> bool:
        """启用自动训练"""
        try:
            self.auto_training_enabled = True
            self._start_auto_training_monitor()
            logger.info("自动训练已启用")
            return True
            
        except Exception as e:
            logger.error(f"启用自动训练失败: {e}")
            return False
    
    def disable_auto_training(self) -> bool:
        """禁用自动训练"""
        try:
            self.auto_training_enabled = False
            if self.auto_training_thread:
                self.auto_training_thread = None
            logger.info("自动训练已禁用")
            return True
            
        except Exception as e:
            logger.error(f"禁用自动训练失败: {e}")
            return False
    
    def _start_auto_training_monitor(self):
        """启动自动训练监控"""
        def auto_training_loop():
            logger.info("自动训练监控启动")
            
            while self.auto_training_enabled:
                try:
                    # 检查是否需要自动训练
                    if self._should_auto_train():
                        logger.info("开始自动训练")
                        self.start_training_session()
                    
                    # 等待下一次检查
                    time.sleep(3600)  # 每小时检查一次
                    
                except Exception as e:
                    logger.error(f"自动训练监控错误: {e}")
                    time.sleep(60)  # 出错后等待1分钟
            
            logger.info("自动训练监控停止")
        
        if not self.auto_training_thread or not self.auto_training_thread.is_alive():
            self.auto_training_thread = Thread(target=auto_training_loop, daemon=True)
            self.auto_training_thread.start()
    
    def _should_auto_train(self) -> bool:
        """判断是否应该进行自动训练"""
        try:
            # 检查是否有足够的训练数据
            data_stats = self.training_data.get_data_statistics()
            if data_stats["total_data_points"] < 100:  # 最少100条数据
                return False
            
            # 检查距离上次训练的时间
            if self.model_trainer.last_training_time:
                time_since_last_training = datetime.utcnow() - self.model_trainer.last_training_time
                if time_since_last_training < timedelta(seconds=self.config.auto_training_interval):
                    return False
            
            # 检查训练是否正在进行
            if self.model_trainer.is_training:
                return False
            
            return True
            
        except Exception as e:
            logger.error(f"判断自动训练条件失败: {e}")
            return False
    
    def get_learning_status(self) -> Dict:
        """获取学习状态"""
        data_stats = self.training_data.get_data_statistics()
        training_status = self.model_trainer.get_training_status()
        
        return {
            "auto_training_enabled": self.auto_training_enabled,
            "training_enabled": self.config.training_enabled,
            "data_statistics": data_stats,
            "training_status": training_status,
            "next_auto_training_check": "每小时检查一次"
        }


if __name__ == "__main__":
    # 测试自主学习模块
    training_config = TrainingConfig({
        "training_enabled": True,
        "max_training_data": 1000,
        "auto_training_interval": 3600,  # 1小时
        "min_quality_score": 0.8,
        "model_save_path": "./data/models",
        "training_data_path": "./data/training"
    })
    
    self_learning = SelfLearning(training_config)
    
    # 测试添加训练数据
    test_interactions = [
        {
            "user_input": "帮我打开记事本",
            "ai_response": "好的，我现在为您打开记事本。",
            "intent": "open_application",
            "entities": {"application": "notepad"},
            "quality_score": 0.95,
            "session_id": "test_session"
        },
        {
            "user_input": "现在几点了",
            "ai_response": "当前时间是：2024-01-01 12:00:00",
            "intent": "get_time",
            "entities": {},
            "quality_score": 0.9,
            "session_id": "test_session"
        }
    ]
    
    for interaction in test_interactions:
        self_learning.add_interaction_for_training(interaction)
    
    # 获取数据统计
    data_stats = self_learning.training_data.get_data_statistics()
    print(f"数据统计: {data_stats}")
    
    # 获取学习状态
    learning_status = self_learning.get_learning_status()
    print(f"学习状态: {learning_status}")
    
    # 测试训练会话
    print("开始训练测试...")
    self_learning.start_training_session()
    
    # 等待训练进度
    time.sleep(3)
    
    # 获取训练状态
    training_status = self_learning.model_trainer.get_training_status()
    print(f"训练状态: {training_status}")
    
    print("自主学习模块测试完成")
