import unittest
from domain.repository_tools import descriptor,decision,runtime_facts

class RepositoryRiskTests(unittest.TestCase):
    def test_fixed_registry_risk_is_monotone_and_unknown_capability_is_denied(self):
        backend={'backend':'windows-lpac-python-v1','helper_sha256':'a'*64,'runtime_sha256':'b'*64,
            'preflight':'mandatory_in_each_native_job_before_project_execution'}
        for kind,risk in (('repo.read','low'),('repo.search','low'),('repo.patch','low'),('tests.run','medium'),('model.request','medium'),('context.index','medium')):
            with self.subTest(kind=kind):
                facts=runtime_facts(kind,backend)
                self.assertEqual(risk,decision(kind,facts)['risk_level'])
                for capability in ('external_write','network','unknown','child_processes'):
                    with self.assertRaises(ValueError): decision(kind,{**facts,'capabilities':facts['capabilities']+[capability]})
                with self.assertRaises(ValueError): decision(kind,{**facts,'risk_level':'low'})
        facts=runtime_facts('tests.run',backend)
        for patch in ({'pins_verified':False},{'mandatory_canary':False},{'backend':'remote'}, {'backend':'host-python'},{'fixed_snapshot':False}):
            with self.assertRaises(ValueError): decision('tests.run',{**facts,**patch})
            with self.assertRaises(ValueError): decision('context.index',{**runtime_facts('context.index',backend),**patch})
        with self.assertRaises(ValueError): decision('plugin.execute')
        self.assertEqual('high',descriptor('host.publish')['minimum_risk'])
        self.assertEqual('2',descriptor('repo.patch')['tool_version'])
        self.assertEqual(2,descriptor('repo.patch')['input_schema_version'])
