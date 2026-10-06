"""确定性模拟后端：只返回测试事件，绝不创建子进程或执行项目代码。"""
from domain.sandbox import SandboxDenied


class SimulatedSandboxBackend:
    SCENARIOS = {'success', 'failure', 'timeout', 'cancelled', 'retry_exhausted', 'retry_success'}

    def execute(self, scenario):
        if scenario not in self.SCENARIOS:
            raise SandboxDenied('UNKNOWN_SIMULATION_SCENARIO')
        count = 2 if scenario.startswith('retry_') else 1
        attempts = []
        for number in range(1, count + 1):
            outcome = ('success' if scenario == 'success' or (scenario == 'retry_success' and number == 2)
                       else 'timeout' if scenario == 'timeout' else 'cancelled' if scenario == 'cancelled' else 'failure')
            attempts.append({'attempt': number, 'simulated_outcome': outcome, 'executed': False})
        status = 'simulated_' + ('retry_exhausted' if scenario == 'retry_exhausted' else attempts[-1]['simulated_outcome'])
        return {'status': status, 'simulation': True, 'scenario': scenario, 'attempts': attempts,
                'tests_executed': False, 'code_verified': False, 'original_project_modified': False,
                'notice': '仅模拟执行结果；没有运行测试命令，也没有验证生成代码。'}
