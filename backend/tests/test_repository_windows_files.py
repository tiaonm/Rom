"""Path parser checks plus opt-in REAL Windows handle/identity races."""
import hashlib
import ctypes
from ctypes import wintypes as w
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from runtime.repository_windows_files import WindowsRepositoryFiles, RepositoryPathError, relative_name, absolute_name


class RepositoryNameTests(unittest.TestCase):
    def test_namespace_traversal_ads_unicode_and_win32_alias_inputs_are_rejected(self):
        for name in ("", "../x", "a/../x", "a//x", "file:secret", "x.", "x ", "NUL.py",
                     "COM¹.txt", "a\x00b", "e\u0301.py", "C:/x", "\\\\server\\x", "a*", "a?"):
            with self.subTest(name=name), self.assertRaises(RepositoryPathError):
                relative_name(name)
        for path in ("C:relative", "C:\\", "\\\\?\\C:\\repo", "\\\\.\\C:\\repo", "\\\\server\\share", "C:\\a\\..\\b"):
            with self.subTest(path=path), self.assertRaises(RepositoryPathError):
                absolute_name(path)
        self.assertEqual("é.py", relative_name("é.py"))
        self.assertEqual("C:\\repo", absolute_name("c:/repo"))

    @unittest.skipIf(os.name == "nt", "non-Windows fail-closed check")
    def test_unsupported_platform_does_not_fallback_to_path_resolve(self):
        with self.assertRaisesRegex(RepositoryPathError, "WINDOWS_BACKEND_REQUIRED"):
            WindowsRepositoryFiles("C:\\repo", ["file.py"], internal_roots=["C:\\host-data"])


@unittest.skipUnless(os.name == "nt" and os.environ.get("ASTRACORE_REPOSITORY_NATIVE") == "1", "explicit repository native acceptance only")
class RepositoryWindowsFilesTests(unittest.TestCase):
    def setUp(self):
        validation = ROOT / "validation"
        validation.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="repository-path-", dir=validation)
        self.base = Path(self.temp.name).resolve()
        self.assertEqual(validation.resolve(), self.base.parent)
        self.root, self.outside, self.internal = self.base / "project", self.base / "outside", self.base / "internal"
        for directory in (self.root, self.outside, self.internal):
            directory.mkdir()
        (self.root / "sub").mkdir()
        self.source = self.root / "sub" / "module.py"
        self.source.write_bytes(b"value = 1\n")
        (self.outside / "secret.py").write_bytes(b"SYNTHETIC_OUTSIDE_MUST_NOT_BE_READ")
        self.links = []

    def tearDown(self):
        for link in self.links:
            # Remove only the junction entry, never recurse into its destination.
            if link.exists():
                os.rmdir(link)
        self.assertEqual((ROOT / "validation").resolve(), self.base.parent)
        self.assertTrue(self.base.name.startswith("repository-path-"))
        self.temp.cleanup()

    def files(self, allowed=("sub/module.py",)):
        return WindowsRepositoryFiles(str(self.root), allowed, internal_roots=[str(self.internal)],
                                      write_names=["sub/module.py"] if "sub/module.py" in allowed else [])

    def junction(self, link, target):
        self.assertTrue(link.absolute().is_relative_to(self.base))
        self.assertTrue(target.resolve().is_relative_to(self.base))
        result = subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, timeout=5)
        self.assertEqual(0, result.returncode)
        self.links.append(link)

    def test_same_handle_read_write_and_identity_binding(self):
        files = self.files()
        with files.open("sub/module.py") as handle:
            self.assertEqual(b"value = 1\n", handle.read())
            identity = handle.identity
            with self.assertRaises(RepositoryPathError):
                handle.replace(hashlib.sha256(b"value = 1\n").hexdigest(), b"value = 2\n")
        with files.open("sub/module.py", writable=True, expected_identity=identity) as handle:
            handle.replace(hashlib.sha256(b"value = 1\n").hexdigest(), b"value = 2\n")
        self.assertEqual(b"value = 2\n", self.source.read_bytes())
        with self.assertRaisesRegex(RepositoryPathError, "HANDLE_CLOSED"):
            handle.read()

    def test_parent_rename_and_competing_writer_are_blocked_while_reading(self):
        files = self.files()
        with files.open("sub/module.py") as handle:
            with self.assertRaises(PermissionError):
                self.source.write_bytes(b"overwrite")
            parent, moved = self.source.parent, self.root / "moved"
            self.assertTrue(parent.resolve().is_relative_to(self.base))
            self.assertTrue(moved.absolute().is_relative_to(self.base))
            with self.assertRaises(PermissionError):
                parent.rename(moved)
            self.assertEqual(b"value = 1\n", handle.read())

    def test_junction_and_post_snapshot_parent_swap_cannot_read_outside(self):
        files = self.files()
        with files.open("sub/module.py") as handle:
            identity = handle.identity
        parent, original = self.root / "sub", self.root / "original"
        self.assertTrue(parent.resolve().is_relative_to(self.base))
        self.assertTrue(original.absolute().is_relative_to(self.base))
        parent.rename(original)
        self.junction(parent, self.outside)
        with self.assertRaisesRegex(RepositoryPathError, "REPARSE_POINT_DENIED"):
            with files.open("sub/module.py", expected_identity=identity):
                self.fail("must not expose a handle")
        self.junction(self.root / "escape", self.outside)
        with self.assertRaises(RepositoryPathError):
            with self.files(("escape/secret.py",)).open("escape/secret.py"):
                self.fail("must not expose outside content")

    def test_hardlinks_case_alias_unknown_names_and_byte_limit_are_denied(self):
        files = self.files()
        with self.assertRaisesRegex(RepositoryPathError, "SCOPE_DENIED"):
            with files.open("sub/MODULE.PY"):
                self.fail()
        with self.assertRaisesRegex(RepositoryPathError, "SCOPE_DENIED"):
            with files.open("unknown.py"):
                self.fail()
        with files.open("sub/module.py") as handle:
            with self.assertRaisesRegex(RepositoryPathError, "READ_LIMIT"):
                handle.read(max_bytes=1)
        os.link(self.source, self.root / "alias.py")
        with self.assertRaisesRegex(RepositoryPathError, "HARD_LINK_DENIED"):
            with files.open("sub/module.py"):
                self.fail()

    def test_replaced_file_identity_and_unapproved_publish_base_are_denied(self):
        files = self.files()
        with files.open("sub/module.py") as handle:
            identity = handle.identity
        replacement = self.root / "replacement.py"
        replacement.write_bytes(self.source.read_bytes())
        os.replace(replacement, self.source)
        with self.assertRaisesRegex(RepositoryPathError, "FILE_ID_CHANGED"):
            with files.open("sub/module.py", expected_identity=identity):
                self.fail()
        with files.open("sub/module.py", writable=True) as handle:
            with self.assertRaisesRegex(RepositoryPathError, "SOURCE_CHANGED"):
                handle.replace("0" * 64, b"must not write")
        self.assertEqual(b"value = 1\n", self.source.read_bytes())

    def test_host_internal_resources_and_case_colliding_catalog_are_denied(self):
        with self.assertRaisesRegex(RepositoryPathError, "PROTECTED_RESOURCE"):
            WindowsRepositoryFiles(str(self.internal), ["secret.py"], internal_roots=[str(self.internal)])
        with self.assertRaisesRegex(RepositoryPathError, "NAME_COLLISION"):
            self.files(("sub/module.py", "sub/MODULE.PY"))

    def test_readable_only_file_ads_and_trailing_aliases_cannot_be_written_or_selected(self):
        (self.root / "interface.py").write_bytes(b"public_interface = True\n")
        files = self.files(("sub/module.py", "interface.py"))
        with files.open("interface.py") as handle:
            self.assertIn(b"public_interface", handle.read())
        with self.assertRaisesRegex(RepositoryPathError, "WRITE_DENIED"):
            with files.open("interface.py", writable=True):
                self.fail()
        Path(str(self.source) + ":secret").write_bytes(b"SYNTHETIC_ADS_SECRET")
        for name in ("sub/module.py:secret", "sub/module.py.", "sub/module.py "):
            with self.subTest(name=name), self.assertRaises(RepositoryPathError):
                with files.open(name):
                    self.fail()
        with files.open("sub/module.py") as handle:
            self.assertEqual(b"value = 1\n", handle.read())

    def test_real_short_name_alias_is_rejected(self):
        files = self.files()
        function = files.api.dll.GetShortPathNameW
        function.argtypes, function.restype = [w.LPCWSTR, w.LPWSTR, w.DWORD], w.DWORD
        candidates = [str(self.root), files.api.known_folder("905E63B6-C1BF-494E-B29C-65B732D3D21A")]
        for candidate in candidates:
            result = ctypes.create_unicode_buffer(32768)
            length = function(candidate, result, len(result))
            if length and result.value != candidate:
                alias = WindowsRepositoryFiles(result.value, ["sub/module.py"], internal_roots=[str(self.internal)])
                with self.assertRaisesRegex(RepositoryPathError, "PATH_ALIAS_DENIED"):
                    with alias.open("sub/module.py"):
                        self.fail()
                return
        self.fail("native 8.3 alias fixture unavailable; this acceptance gate is not passed")

    def test_unicode_normalization_and_non_bmp_names_use_windows_identity_rules(self):
        for name in ("é.py", "e\u0301.py", "😀x", "😀y"):
            (self.root / name).write_bytes(name.encode())
        with self.assertRaisesRegex(RepositoryPathError, "PATH_UNSAFE"):
            self.files(("e\u0301.py",))
        files = self.files(("é.py", "😀x", "😀y"))
        for name in ("é.py", "😀x", "😀y"):
            with files.open(name) as handle:
                self.assertEqual(name.encode(), handle.read())

    @unittest.skipUnless(os.environ.get('ASTRACORE_REPOSITORY_PRIVILEGED') == '1',
                         'requires native symlink fixture privilege; gate remains unverified')
    def test_real_leaf_symbolic_link_is_rejected(self):
        link = self.root / 'linked.py'
        # Creating this test fixture is explicit; never follow its target.
        os.symlink(self.outside / 'secret.py', link)
        try:
            with self.assertRaisesRegex(RepositoryPathError, 'REPARSE_POINT_DENIED'):
                with self.files(('linked.py',)).open('linked.py'):
                    self.fail()
        finally:
            link.unlink()

    @unittest.skipUnless(os.environ.get('ASTRACORE_REPOSITORY_PRIVILEGED') == '1',
                         'requires native case-sensitive directory fixture; gate remains unverified')
    def test_real_case_sensitive_directory_is_rejected(self):
        directory = self.root / 'case-sensitive'
        directory.mkdir()
        self.assertTrue(directory.resolve().is_relative_to(self.base))
        result = subprocess.run(['fsutil', 'file', 'setCaseSensitiveInfo', str(directory), 'enable'],
                                capture_output=True, timeout=5)
        self.assertEqual(0, result.returncode, 'native case-sensitive fixture unavailable; gate failed')
        try:
            (directory / 'code.py').write_bytes(b'value = 1\n')
            with self.assertRaisesRegex(RepositoryPathError, 'CASE_SENSITIVE_DIRECTORY_DENIED'):
                with self.files(('case-sensitive/code.py',)).open('case-sensitive/code.py'):
                    self.fail()
        finally:
            # Only this freshly created, owned directory is changed.
            (directory / 'code.py').unlink(missing_ok=True)
            result = subprocess.run(['fsutil', 'file', 'setCaseSensitiveInfo', str(directory), 'disable'],
                                    capture_output=True, timeout=5)
            self.assertEqual(0, result.returncode)
