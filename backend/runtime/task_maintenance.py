"""可信内核周期维护：恢复租约、预算到期及已有有限计划的确定性推进。"""

import asyncio
import logging

from sqlalchemy import select

from domain.task_kernel import TaskStatus, new_uuid7, utc_now
from infrastructure.task_kernel_schema import orchestration_specs, tasks

logger = logging.getLogger(__name__)


class TaskMaintenance:
    def __init__(self, task_service, queue_service, interval_seconds=2, orchestrator=None):
        self.tasks = task_service
        self.queue = queue_service
        self.interval = interval_seconds
        self.stopped = asyncio.Event()
        self.orchestrator = orchestrator
        self.cursor = ""
        self.last_error = None
        self.last_cycle_at = None

    def tick(self, now=None):
        """仅查询元数据，契约或意图正文被删除也不能阻止预算到期。"""
        timestamp = now or utc_now()
        with self.tasks.store.engine.connect() as connection:
            expired = connection.execute(select(tasks.c.task_id, tasks.c.version).join(
                orchestration_specs, orchestration_specs.c.task_id == tasks.c.task_id
            ).where(orchestration_specs.c.deadline_at <= timestamp,
                    tasks.c.status.notin_(["succeeded", "failed", "cancelled", "timed_out"])
            ).limit(100)).all()
        count = 0
        for task_id, version in expired:
            try:
                self.tasks.execute_command(task_id, "timeout", expected_version=version,
                    idempotency_key=f"deadline-{task_id}-{version}",
                    correlation_id=new_uuid7(), actor_id="system:deadline-monitor")
                count += 1
            except Exception:
                # 并发推进时保留乐观锁结果；单条错误不能中断整轮扫描。
                logger.exception("任务预算维护失败: %s", task_id)
        return count

    def advance_ready(self):
        """不调用 approve/accept；复用编排器停在人工边界，重启后从持久化状态续跑。"""
        if self.orchestrator is None:
            return 0
        with self.tasks.store.engine.connect() as connection:
            rows = connection.execute(select(tasks.c.task_id).join(orchestration_specs,
                orchestration_specs.c.task_id == tasks.c.task_id).where(
                tasks.c.status.in_(["created", "planning", "running", "verifying"]),
                tasks.c.task_id > self.cursor).order_by(tasks.c.task_id).limit(100)).all()
        # 游标轮转，等待审批的前 100 项不能饿死后续任务。
        self.cursor = rows[-1][0] if len(rows) == 100 else ""
        count = 0
        for (task_id,) in rows:
            if self.stopped.is_set():
                break
            try:
                self.orchestrator.advance(task_id, correlation_id=new_uuid7(),
                                          actor_id="system:orchestration-driver")
                count += 1
            except Exception as exc:
                # 不记录工具输入或异常正文；并发版本冲突下个周期重新读取。
                self.last_error = type(exc).__name__
                logger.warning("自动推进暂未完成 task=%s type=%s", task_id, type(exc).__name__)
        return count

    def cycle(self):
        self.last_error = None
        self.tick()
        self.queue.recover_expired()
        self.advance_ready()
        self.last_cycle_at = utc_now().isoformat()

    def status(self):
        return {"automatic_progression": self.orchestrator is not None,
                "last_cycle_at": self.last_cycle_at, "last_error": self.last_error}

    async def run(self):
        """退出时等当前数据库工作完成，再由 lifespan 关闭数据库连接池。"""
        while not self.stopped.is_set():
            try:
                await asyncio.to_thread(self.cycle)
            except Exception:
                logger.exception("可信内核周期维护失败")
            try:
                await asyncio.wait_for(self.stopped.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                pass

    def stop(self):
        self.stopped.set()
