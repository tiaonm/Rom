"""Fail-closed local NTFS handles for repository intake/read/publication.

No model-facing path API. Callers supply a host-approved relative allowlist and
must separately enforce consent, grant, budgets and publication approval.
CreateFile sharing locks, reparse inspection and final identity checks stay alive
through the actual I/O; Path.resolve is not used as a security boundary.
"""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes as w
from dataclasses import dataclass
import hashlib
import ntpath
import os
import re
import stat
import time
import unicodedata
import uuid


class RepositoryPathError(ValueError):
    """Only a fixed code is exposed; never include rejected host paths."""


def relative_name(value):
    if not isinstance(value, str) or not value or len(value) > 240:
        raise RepositoryPathError("PATH_UNSAFE")
    value = value.replace("/", "\\")
    if ntpath.isabs(value) or ntpath.splitdrive(value)[0]:
        raise RepositoryPathError("PATH_UNSAFE")
    for segment in value.split("\\"):
        if (segment in ("", ".", "..") or segment[-1:] in (".", " ")
                or unicodedata.normalize("NFC", segment) != segment
                or any(ord(c) < 32 or c in '<>:"|?*' for c in segment)):
            raise RepositoryPathError("PATH_UNSAFE")
        stem = segment.split(".", 1)[0].upper()
        if stem in {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} or re.fullmatch(r"(?:COM|LPT)[1-9¹²³]", stem):
            raise RepositoryPathError("PATH_UNSAFE")
    return value


def absolute_name(value):
    if not isinstance(value, str) or value.startswith(("\\", "/")):
        raise RepositoryPathError("PATH_UNSAFE")
    drive, tail = ntpath.splitdrive(value.replace("/", "\\"))
    if not re.fullmatch(r"[A-Za-z]:", drive) or not tail.startswith("\\"):
        raise RepositoryPathError("PATH_UNSAFE")
    tail = tail[1:]
    if not tail:
        raise RepositoryPathError("ROOT_TOO_BROAD")
    return drive.upper() + "\\" + relative_name(tail)


class _ByHandleInfo(ctypes.Structure):
    _fields_ = [("attributes", w.DWORD), ("created", w.FILETIME), ("accessed", w.FILETIME),
                ("written", w.FILETIME), ("volume", w.DWORD), ("size_high", w.DWORD),
                ("size_low", w.DWORD), ("links", w.DWORD), ("index_high", w.DWORD), ("index_low", w.DWORD)]


class _FileId(ctypes.Structure):
    _fields_ = [("volume", ctypes.c_ulonglong), ("identifier", ctypes.c_ubyte * 16)]


@dataclass(frozen=True)
class FileIdentity:
    volume: int
    file_id: str


class _Windows:
    def __init__(self):
        if os.name != "nt":
            raise RepositoryPathError("WINDOWS_BACKEND_REQUIRED")
        self.dll = ctypes.WinDLL("kernel32", use_last_error=True)
        declarations = {
            "CreateFileW": ([w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE], w.HANDLE),
            "CloseHandle": ([w.HANDLE], w.BOOL),
            "GetFileType": ([w.HANDLE], w.DWORD),
            "GetFileInformationByHandle": ([w.HANDLE, ctypes.POINTER(_ByHandleInfo)], w.BOOL),
            "GetFileInformationByHandleEx": ([w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD], w.BOOL),
            "GetFinalPathNameByHandleW": ([w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD], w.DWORD),
            "GetLongPathNameW": ([w.LPCWSTR, w.LPWSTR, w.DWORD], w.DWORD),
            "CompareStringOrdinal": ([w.LPCWSTR, ctypes.c_int, w.LPCWSTR, ctypes.c_int, w.BOOL], ctypes.c_int),
            "GetDriveTypeW": ([w.LPCWSTR], w.UINT),
            "GetVolumeInformationW": ([w.LPCWSTR, w.LPWSTR, w.DWORD, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, w.LPWSTR, w.DWORD], w.BOOL),
            "ReadFile": ([w.HANDLE, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.c_void_p], w.BOOL),
            "WriteFile": ([w.HANDLE, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.c_void_p], w.BOOL),
            "SetFilePointerEx": ([w.HANDLE, ctypes.c_longlong, ctypes.c_void_p, w.DWORD], w.BOOL),
            "SetEndOfFile": ([w.HANDLE], w.BOOL),
            "FlushFileBuffers": ([w.HANDLE], w.BOOL),
        }
        for name, (args, result) in declarations.items():
            function = getattr(self.dll, name)
            function.argtypes, function.restype = args, result

    @staticmethod
    def require(success, code="PATH_BACKEND_FAILURE"):
        if not success:
            raise RepositoryPathError(code)

    def equal(self, a, b):
        # Python len counts Unicode code points; Win32 lengths count UTF-16 units.
        # Null-terminated lengths avoid truncating names containing non-BMP text.
        result = self.dll.CompareStringOrdinal(a, -1, b, -1, True)
        self.require(result)
        return result == 2

    def within(self, path, parent):
        return self.equal(path, parent) or (len(path) > len(parent) and path[len(parent)] == "\\" and self.equal(path[:len(parent)], parent))

    def known_folder(self, guid):
        shell = ctypes.WinDLL("shell32", use_last_error=True)
        ole = ctypes.WinDLL("ole32", use_last_error=True)
        shell.SHGetKnownFolderPath.argtypes = [ctypes.c_void_p, w.DWORD, w.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
        shell.SHGetKnownFolderPath.restype = ctypes.c_long
        ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        raw = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(guid).bytes_le)
        pointer = ctypes.c_void_p()
        if shell.SHGetKnownFolderPath(ctypes.byref(raw), 0, None, ctypes.byref(pointer)) != 0:
            raise RepositoryPathError("KNOWN_FOLDER_UNAVAILABLE")
        try:
            return absolute_name(ctypes.wstring_at(pointer))
        finally:
            ole.CoTaskMemFree(pointer)

    def inspect(self, handle, expected_path, *, directory):
        self.require(self.dll.GetFileType(handle) == 1, "NON_DISK_RESOURCE")
        info, file_id = _ByHandleInfo(), _FileId()
        self.require(self.dll.GetFileInformationByHandle(handle, ctypes.byref(info)))
        if info.attributes & 0x400:
            raise RepositoryPathError("REPARSE_POINT_DENIED")
        if bool(info.attributes & 0x10) != directory:
            raise RepositoryPathError("RESOURCE_TYPE_CHANGED")
        if not directory and info.links != 1:
            raise RepositoryPathError("HARD_LINK_DENIED")
        if directory:
            flags = w.DWORD()
            self.require(self.dll.GetFileInformationByHandleEx(handle, 23, ctypes.byref(flags), ctypes.sizeof(flags)), "CASE_POLICY_UNAVAILABLE")
            if flags.value:
                raise RepositoryPathError("CASE_SENSITIVE_DIRECTORY_DENIED")
        self.require(self.dll.GetFileInformationByHandleEx(handle, 18, ctypes.byref(file_id), ctypes.sizeof(file_id)), "FILE_ID_UNAVAILABLE")
        final = ctypes.create_unicode_buffer(32768)
        length = self.dll.GetFinalPathNameByHandleW(handle, final, len(final), 0)
        self.require(0 < length < len(final), "FINAL_PATH_UNAVAILABLE")
        resolved = final.value
        if not resolved.startswith("\\\\?\\") or resolved[4:].startswith("UNC\\"):
            raise RepositoryPathError("FINAL_PATH_UNSAFE")
        resolved = resolved[4:]
        long_name = ctypes.create_unicode_buffer(32768)
        length = self.dll.GetLongPathNameW(expected_path, long_name, len(long_name))
        self.require(0 < length < len(long_name), "LONG_NAME_UNAVAILABLE")
        if not self.equal(resolved, expected_path) or not self.equal(long_name.value, expected_path):
            raise RepositoryPathError("PATH_ALIAS_DENIED")
        return FileIdentity(file_id.volume, bytes(file_id.identifier).hex()), (info.size_high << 32) | info.size_low


class LockedRepositoryFile:
    def __init__(self, api, handle, path, identity, writable):
        self._api, self._handle, self._path = api, handle, path
        self.identity, self.writable = identity, writable
        self.read_bytes = 0

    def _check(self):
        if self._handle is None:
            raise RepositoryPathError("HANDLE_CLOSED")
        identity, size = self._api.inspect(self._handle, self._path, directory=False)
        if identity != self.identity:
            raise RepositoryPathError("FILE_ID_CHANGED")
        return size

    def read(self, max_bytes=512 * 1024):
        if type(max_bytes) is not int or not 0 <= max_bytes <= 512 * 1024:
            raise RepositoryPathError("READ_LIMIT")
        size = self._check()
        if size > max_bytes:
            raise RepositoryPathError("READ_LIMIT")
        self._api.require(self._api.dll.SetFilePointerEx(self._handle, 0, None, 0))
        result = bytearray()
        while len(result) < size:
            buffer = ctypes.create_string_buffer(min(65536, size - len(result)))
            count = w.DWORD()
            self._api.require(self._api.dll.ReadFile(self._handle, buffer, len(buffer), ctypes.byref(count), None), "READ_FAILED")
            if not count.value:
                raise RepositoryPathError("READ_INCOMPLETE")
            result.extend(buffer.raw[:count.value])
            self.read_bytes += count.value
        if self._check() != size:
            raise RepositoryPathError("SOURCE_CHANGED")
        return bytes(result)

    def replace(self, expected_sha256, content):
        """Publisher-only primitive; partial I/O failure must be journaled as unknown."""
        if not self.writable or not isinstance(content, bytes) or len(content) > 512 * 1024:
            raise RepositoryPathError("WRITE_DENIED")
        if hashlib.sha256(self.read()).hexdigest() != expected_sha256:
            raise RepositoryPathError("SOURCE_CHANGED")
        self._api.require(self._api.dll.SetFilePointerEx(self._handle, 0, None, 0))
        offset = 0
        while offset < len(content):
            buffer = ctypes.create_string_buffer(content[offset:offset + 65536])
            count = w.DWORD()
            self._api.require(self._api.dll.WriteFile(self._handle, buffer, len(buffer) - 1, ctypes.byref(count), None), "WRITE_OUTCOME_UNKNOWN")
            if not count.value:
                raise RepositoryPathError("WRITE_OUTCOME_UNKNOWN")
            offset += count.value
        self._api.require(self._api.dll.SetEndOfFile(self._handle), "WRITE_OUTCOME_UNKNOWN")
        self._api.require(self._api.dll.FlushFileBuffers(self._handle), "WRITE_OUTCOME_UNKNOWN")
        if self.read() != content:
            raise RepositoryPathError("WRITE_OUTCOME_UNKNOWN")

    def restore_mtime(self, mtime_ns):
        """Restore backup metadata on this same handle; journal separately."""
        if not self.writable or type(mtime_ns) is not int or mtime_ns < 0:
            raise RepositoryPathError('WRITE_DENIED')
        ticks = mtime_ns // 100 + 116444736000000000
        value = w.FILETIME(ticks & 0xffffffff, ticks >> 32)
        self._api.dll.SetFileTime.argtypes = [w.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(w.FILETIME)]
        self._api.dll.SetFileTime.restype = w.BOOL
        self._api.require(self._api.dll.SetFileTime(self._handle, None, None, ctypes.byref(value)), 'WRITE_OUTCOME_UNKNOWN')
        self._api.require(self._api.dll.FlushFileBuffers(self._handle), 'WRITE_OUTCOME_UNKNOWN')


class WindowsRepositoryFiles:
    def __init__(self, root, allowed_names, *, internal_roots, write_names=()):
        self.root = absolute_name(root)
        self.allowed = tuple(relative_name(name) for name in allowed_names)
        self.writable = frozenset(relative_name(name) for name in write_names)
        if not 1 <= len(self.allowed) <= 128:
            raise RepositoryPathError("ALLOWLIST_REQUIRED")
        if not self.writable.issubset(self.allowed) or len(self.writable) > 4:
            raise RepositoryPathError("WRITE_SCOPE_INVALID")
        self.api = _Windows()
        for i, name in enumerate(self.allowed):
            if any(self.api.equal(name, other) for other in self.allowed[:i]):
                raise RepositoryPathError("NAME_COLLISION")
        drive_root = self.root[:3]
        self.api.require(self.api.dll.GetDriveTypeW(drive_root) == 3, "LOCAL_FIXED_VOLUME_REQUIRED")
        filesystem = ctypes.create_unicode_buffer(32)
        self.api.require(self.api.dll.GetVolumeInformationW(drive_root, None, 0, None, None, None, filesystem, len(filesystem)))
        if filesystem.value != "NTFS":
            raise RepositoryPathError("NTFS_REQUIRED")
        profile = self.api.known_folder("5E6C858F-0E22-4760-9AFE-EA3317B67173")
        if self.api.within(profile, self.root):
            raise RepositoryPathError("ROOT_TOO_BROAD")
        self.forbidden = [self.api.known_folder(guid) for guid in (
            "F38BF404-1D43-42F2-9305-67DE0B28FC23", "905E63B6-C1BF-494E-B29C-65B732D3D21A",
            "7C5A40EF-A0FB-4BFC-874A-C0F2E0B9FA8E", "62AB5D82-FDC1-4DC3-A9DD-070D1D495D97",
            "F1B32785-6FBA-4FCF-9D55-7B8E7F157091", "3EB685DB-65F9-4CF6-A03A-E3EF65729F3D")]
        if not internal_roots:
            raise RepositoryPathError("INTERNAL_RESOURCE_POLICY_REQUIRED")
        self.forbidden.extend(absolute_name(path) for path in internal_roots)
        self.forbidden.extend(profile + "\\" + name for name in (".ssh", ".aws", ".azure", ".codex", ".kube"))
        for name in self.allowed:
            path = self.root + "\\" + name
            if any(self.api.within(path, protected) for protected in self.forbidden):
                raise RepositoryPathError("PROTECTED_RESOURCE")

    @contextmanager
    def directory(self, relative=None):
        """Keep every ancestor locked while enumerating an approved root.

        Metadata access does not grant access to file bodies. Entries are never
        followed until this method has independently rejected reparses/aliases.
        """
        path = self.root if relative is None else self.root + "\\" + relative_name(relative)
        if any(self.api.within(path, protected) for protected in self.forbidden):
            raise RepositoryPathError('PROTECTED_RESOURCE')
        handles = []
        try:
            current = path[:3]
            for segment in [None, *path[3:].split('\\')]:
                if segment is not None:
                    current = ntpath.join(current, segment)
                handle = self.api.dll.CreateFileW(current, 0x80, 1, None, 3,
                    0x02000000 | 0x00200000, None)
                if handle == ctypes.c_void_p(-1).value:
                    raise RepositoryPathError('RESOURCE_LOCK_UNAVAILABLE')
                handles.append(handle)
                identity, _ = self.api.inspect(handle, current, directory=True)
            yield path, identity
            if self.api.inspect(handles[-1], path, directory=True)[0] != identity:
                raise RepositoryPathError('SOURCE_CHANGED')
        finally:
            for handle in reversed(handles):
                self.api.dll.CloseHandle(handle)

    def inventory(self, *, timeout_seconds=30, locked_files=None):
        """Bounded metadata only; excluded links/private trees are not traversed."""
        from domain.sandbox import relative_file, SandboxDenied
        started = time.monotonic()
        rows = []
        def walk(relative=None):
            if time.monotonic() - started >= timeout_seconds:
                raise RepositoryPathError('INTAKE_TIMEOUT')
            with self.directory(relative) as (path, identity):
                # The root and all selected parents stay locked during scandir.
                with os.scandir(path) as entries:
                    children = []
                    for entry in entries:
                        if len(rows) >= 2000:
                            raise RepositoryPathError('DIRECTORY_ENTRY_LIMIT')
                        name = (relative + '/' if relative else '') + entry.name
                        info = entry.stat(follow_symlinks=False)
                        excluded = bool(getattr(info, 'st_file_attributes', 0) & 0x400)
                        try:
                            relative_name(name)
                            relative_file(name)
                        except (RepositoryPathError, SandboxDenied):
                            excluded = True
                        directory = entry.is_dir(follow_symlinks=False)
                        # Windows DirEntry.stat may omit nlink/ino (returning 0).
                        # Such metadata is not proof of identity or one link.
                        if not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink > 1):
                            excluded = True
                        entry_identity = None
                        if directory and not excluded:
                            with self.directory(name) as (_, observed):
                                entry_identity = {'volume': observed.volume, 'file_id': observed.file_id}
                        locked = (locked_files or {}).get(name)
                        if not directory and not excluded and locked is not None:
                            locked._check()
                            entry_identity = {'volume': locked.identity.volume, 'file_id': locked.identity.file_id}
                        elif not directory and not excluded:
                            leaf = path + '\\' + entry.name
                            handle = self.api.dll.CreateFileW(leaf, 0x80, 1, None, 3, 0x00200000, None)
                            if handle == ctypes.c_void_p(-1).value:
                                raise RepositoryPathError('RESOURCE_LOCK_UNAVAILABLE')
                            try:
                                try:
                                    observed, _ = self.api.inspect(handle, leaf, directory=False)
                                    entry_identity = {'volume': observed.volume, 'file_id': observed.file_id}
                                except RepositoryPathError:
                                    excluded = True
                            finally:
                                self.api.dll.CloseHandle(handle)
                        if any(self.api.within(path + '\\' + entry.name, p) for p in self.forbidden):
                            excluded = True
                        if directory and not excluded and len(name.split('/')) >= 8:
                            raise RepositoryPathError('DIRECTORY_DEPTH_LIMIT')
                        rows.append({'name': name, 'directory': directory, 'excluded': excluded,
                            'size': info.st_size if not directory else 0,
                            'mtime_ns': info.st_mtime_ns if not directory else 0,
                            'entry_id': entry_identity, 'parent_identity': {
                                'volume': identity.volume, 'file_id': identity.file_id}})
                        if directory and not excluded:
                            children.append(name)
                        if time.monotonic() - started >= timeout_seconds:
                            raise RepositoryPathError('INTAKE_TIMEOUT')
                for child in sorted(children):
                    walk(child)
        walk()
        return sorted(rows, key=lambda row: row['name'])

    @contextmanager
    def open(self, relative, *, writable=False, expected_identity=None):
        relative = relative_name(relative)
        # Exact canonical catalog names only; case aliases cannot select another ID.
        if relative not in self.allowed:
            raise RepositoryPathError("SCOPE_DENIED")
        if writable and relative not in self.writable:
            raise RepositoryPathError("WRITE_DENIED")
        path = self.root + "\\" + relative
        handles = []
        resource = None
        try:
            parts = path[3:].split("\\")
            current = path[:3]
            for index in range(len(parts) + 1):
                directory = index < len(parts)
                if index:
                    current = ntpath.join(current, parts[index - 1])
                access = 0x80 if directory else (0xC0000000 if writable else 0x80000000)
                handle = self.api.dll.CreateFileW(current, access, 1 if directory or not writable else 0,
                    None, 3, 0x02000000 | 0x00200000, None)
                if handle == ctypes.c_void_p(-1).value:
                    raise RepositoryPathError("RESOURCE_LOCK_UNAVAILABLE")
                handles.append(handle)
                identity, _ = self.api.inspect(handle, current, directory=directory)
            if expected_identity is not None and identity != expected_identity:
                raise RepositoryPathError("FILE_ID_CHANGED")
            resource = LockedRepositoryFile(self.api, handles[-1], path, identity, writable)
            yield resource
        finally:
            if resource is not None:
                resource._handle = None
            for handle in reversed(handles):
                self.api.dll.CloseHandle(handle)
