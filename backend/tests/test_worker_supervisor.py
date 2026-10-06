"""托管进程边界测试：最小凭据、退出和崩溃退避，不启动用户程序。"""
import os
import unittest
from unittest.mock import Mock, patch

from runtime.worker_supervisor import WorkerSupervisor


class WorkerSupervisorTests(unittest.TestCase):
    def test_environment_and_loopback(self):
        with patch.dict(os.environ, {"DEEPSEEK__API_KEY": "never-inherit", "ASTRACORE_WORKER_ROOT_SECRET": "root"}):
            supervisor = WorkerSupervisor("test-root", "http://127.0.0.1:12345")
            env = supervisor.environment("filesystem")
        self.assertNotIn("DEEPSEEK__API_KEY", env)
        self.assertNotIn("ASTRACORE_WORKER_ROOT_SECRET", env)
        self.assertEqual("1", env["ASTRACORE_WORKER_ORCHESTRATED_ONLY"])
        self.assertNotEqual("test-root", env["ASTRACORE_WORKER_TOKEN"])
        self.assertIn("ASTRACORE_WORKER_PARENT_CREATED", env)
        with self.assertRaises(ValueError):
            WorkerSupervisor("root", "https://example.com")

    @patch("runtime.worker_supervisor.subprocess.Popen")
    def test_restart_backoff_and_owned_shutdown(self, popen):
        child = Mock()
        child.poll.return_value = None
        popen.return_value = child
        supervisor = WorkerSupervisor("root", "http://127.0.0.1:12345")
        supervisor.tick()
        self.assertEqual(2, popen.call_count)
        supervisor.tick()
        self.assertEqual(2, popen.call_count)
        child.poll.return_value = 1
        supervisor.tick()
        self.assertEqual(2, popen.call_count)
        self.assertEqual(1, supervisor.restarts["process"])
        supervisor.retry_at = {key: 0 for key in supervisor.retry_at}
        child.poll.return_value = None
        supervisor.tick()
        self.assertEqual(4, popen.call_count)
        supervisor.close()
        self.assertEqual({}, supervisor.children)
        self.assertTrue(child.terminate.called)

    @patch("runtime.worker_supervisor.subprocess.Popen")
    def test_disabled_does_not_spawn(self, popen):
        supervisor = WorkerSupervisor("root", "http://127.0.0.1:12345", enabled=False)
        supervisor.tick()
        popen.assert_not_called()
