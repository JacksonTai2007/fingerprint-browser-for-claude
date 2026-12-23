"""Runs a command on a desktop of its own, so that windows it (or anything it starts) opens are real but never appear on the screen and
never take the focus. Standard input and output are passed through. When this process ends, everything it started is ended too.

  python tests/hidden_desktop.py <name> <command line…>
"""
import ctypes
import subprocess
import sys
from ctypes import wintypes

user32 = ctypes.WinDLL('user32', use_last_error=True)
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)


class StartupInfo(ctypes.Structure):
    _fields_ = [('cb', wintypes.DWORD), ('lpReserved', wintypes.LPWSTR), ('lpDesktop', wintypes.LPWSTR), ('lpTitle', wintypes.LPWSTR), ('dwX', wintypes.DWORD),
                ('dwY', wintypes.DWORD), ('dwXSize', wintypes.DWORD), ('dwYSize', wintypes.DWORD), ('dwXCountChars', wintypes.DWORD), ('dwYCountChars', wintypes.DWORD),
                ('dwFillAttribute', wintypes.DWORD), ('dwFlags', wintypes.DWORD), ('wShowWindow', wintypes.WORD), ('cbReserved2', wintypes.WORD),
                ('lpReserved2', ctypes.c_void_p), ('hStdInput', wintypes.HANDLE), ('hStdOutput', wintypes.HANDLE), ('hStdError', wintypes.HANDLE)]


class ProcessInformation(ctypes.Structure):
    _fields_ = [('hProcess', wintypes.HANDLE), ('hThread', wintypes.HANDLE), ('dwProcessId', wintypes.DWORD), ('dwThreadId', wintypes.DWORD)]


class JobLimits(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION; only LimitFlags is used."""
    _fields_ = [('times', ctypes.c_int64 * 2), ('LimitFlags', wintypes.DWORD), ('sizes', ctypes.c_size_t * 2), ('ActiveProcessLimit', wintypes.DWORD),
                ('Affinity', ctypes.c_size_t), ('classes', wintypes.DWORD * 2), ('io', ctypes.c_uint64 * 6), ('memory', ctypes.c_size_t * 4)]


def main():
    name, command = sys.argv[1], subprocess.list2cmdline(sys.argv[2:])
    user32.CreateDesktopW.restype = wintypes.HANDLE
    user32.CreateDesktopW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    kernel32.CreateJobObjectW.restype = kernel32.GetStdHandle.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    desktop = user32.CreateDesktopW(name, None, None, 0, 0x10000000, None)  # GENERIC_ALL
    assert desktop, ctypes.WinError(ctypes.get_last_error())
    job = kernel32.CreateJobObjectW(None, None)
    limits = JobLimits(LimitFlags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    assert kernel32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)), ctypes.WinError(ctypes.get_last_error())
    startup, process = StartupInfo(lpDesktop=name, dwFlags=0x100), ProcessInformation()  # STARTF_USESTDHANDLES
    startup.cb = ctypes.sizeof(startup)
    startup.hStdInput, startup.hStdOutput, startup.hStdError = (kernel32.GetStdHandle(wintypes.DWORD(n)) for n in (-10, -11, -12))
    CREATE_SUSPENDED, CREATE_NO_WINDOW = 0x4, 0x08000000
    assert kernel32.CreateProcessW(None, ctypes.create_unicode_buffer(command), None, None, True, CREATE_SUSPENDED | CREATE_NO_WINDOW, None, None,
                                   ctypes.byref(startup), ctypes.byref(process)), ctypes.WinError(ctypes.get_last_error())
    assert kernel32.AssignProcessToJobObject(job, process.hProcess), ctypes.WinError(ctypes.get_last_error())
    kernel32.ResumeThread(wintypes.HANDLE(process.hThread))
    kernel32.WaitForSingleObject(wintypes.HANDLE(process.hProcess), 0xFFFFFFFF)
    code = wintypes.DWORD()
    kernel32.GetExitCodeProcess(wintypes.HANDLE(process.hProcess), ctypes.byref(code))
    sys.exit(code.value)


if __name__ == '__main__':
    main()
