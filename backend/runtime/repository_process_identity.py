"""PID reuse-safe local process facts. Termination uses the inspected handle."""
import ctypes
from ctypes import wintypes as w


def process_fact(pid, *, expected=None, terminate=False):
    dll = ctypes.WinDLL('kernel32', use_last_error=True)
    dll.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]; dll.OpenProcess.restype = w.HANDLE
    dll.CloseHandle.argtypes = [w.HANDLE]
    dll.GetProcessTimes.argtypes = [w.HANDLE] + [ctypes.POINTER(w.FILETIME)] * 4
    dll.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    dll.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]; dll.WaitForSingleObject.restype = w.DWORD
    dll.TerminateProcess.argtypes = [w.HANDLE, w.UINT]
    handle = dll.OpenProcess(0x1000 | 0x100000 | (1 if terminate else 0), False, pid)
    if not handle:
        if ctypes.get_last_error() == 87: return {'pid': pid, 'exited': True}
        raise ValueError('PROCESS_IDENTITY_NOT_VERIFIABLE')
    try:
        if dll.WaitForSingleObject(handle, 0) == 0:
            # A terminated process can retain a PID until all other handles are
            # closed while QueryFullProcessImageName no longer succeeds. The
            # inspected handle is signaled: nothing is alive to kill or replay.
            return {'pid': pid, 'exited': True}
        times = [w.FILETIME() for _ in range(4)]
        size, path = w.DWORD(32768), ctypes.create_unicode_buffer(32768)
        if not dll.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)) or not dll.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
            raise ValueError('PROCESS_IDENTITY_NOT_VERIFIABLE')
        creation = times[0].dwLowDateTime | times[0].dwHighDateTime << 32
        fact = {'pid': pid, 'creation_ticks': creation, 'image_path': path.value, 'exited': dll.WaitForSingleObject(handle, 0) == 0}
        if expected is not None and (expected.get('creation_ticks') != creation or expected.get('image_path', '').casefold() != path.value.casefold()):
            return {'pid': pid, 'exited': True, 'identity_replaced': True, 'terminated': False}
        if terminate and not fact['exited']:
            if not dll.TerminateProcess(handle, 125) or dll.WaitForSingleObject(handle, 5000) != 0:
                raise ValueError('PROCESS_CLEANUP_NOT_VERIFIABLE')
            fact.update(exited=True, terminated=True)
        return fact
    finally:
        dll.CloseHandle(handle)
