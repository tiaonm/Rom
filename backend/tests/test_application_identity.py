"""扫描软件的稳定标识只负责映射，绝不能自动建立信任。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.application_registry import ApplicationRegistry


class ApplicationIdentityTests(unittest.TestCase):
    def test_windows_case_and_separator_normalization(self):
        self.assertEqual(ApplicationRegistry.application_id('记事本', 'C:/Apps/Note.exe'),
                         ApplicationRegistry.application_id('记事本', 'c:\\apps\\note.exe'))
        self.assertRegex(ApplicationRegistry.application_id('记事本', 'C:/Apps/Note.exe'), r'^app-[a-f0-9]{64}$')

    def test_existing_trust_is_reused_but_changed_path_or_hash_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            executable = Path(root) / 'note.exe'
            executable.write_bytes(b'not an executable; fixture only')
            registry = ApplicationRegistry(Path(root) / 'preferences.json', lambda: None, Mock())
            name = '记事本（测试）'
            identity = registry.application_id(name, str(executable))
            self.assertIsNone(registry.get_allowed(identity))
            prefs = registry._defaults()
            prefs['allowed_apps'][name] = {'path': str(executable), 'sha256': registry.calculate_sha256(executable)}
            registry.save_preferences(prefs)
            before = registry.preferences_path.read_bytes()
            self.assertEqual(str(executable), registry.get_allowed(identity)['path'])
            self.assertEqual(str(executable), registry.get_allowed(name)['path'])
            self.assertIsNone(registry.get_allowed(registry.application_id(name, str(Path(root) / 'other.exe'))))
            executable.write_bytes(b'changed')
            self.assertIsNone(registry.get_allowed(identity))
            self.assertEqual(before, registry.preferences_path.read_bytes())

    def test_scan_entry_is_not_implicitly_authorized(self):
        with tempfile.TemporaryDirectory() as root:
            automation = Mock()
            automation.scanner._load_application_index.return_value = {'记事本': 'C:/Apps/note.exe'}
            registry = ApplicationRegistry(Path(root) / 'preferences.json', lambda: automation, Mock())
            self.assertIn('记事本', registry.get_index())
            self.assertIsNone(registry.get_allowed(registry.application_id('记事本', 'C:/Apps/note.exe')))
            self.assertFalse(registry.preferences_path.exists())
