"""旧导入路径兼容层。

真正实现已迁移到 ``services.intent_engine``；保留本文件是为了避免旧代码和
外部调用立即失效。这里禁止重新增加第二份 AIEngine 实现。
"""

from services.intent_engine import AIEngine

__all__ = ["AIEngine"]
