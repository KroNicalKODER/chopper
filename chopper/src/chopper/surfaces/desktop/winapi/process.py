"""Process launch on a named desktop.

Proven route: win32process.STARTUPINFO() + win32process.CreateProcess() with
STARTUPINFO.lpDesktop. subprocess.STARTUPINFO does not reliably carry
lpDesktop; never use it here.
"""
from __future__ import annotations

import ctypes
import msvcrt
import os
import threading
from ctypes import wintypes as wt
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import win32api
import win32con
import win32file
import win32job
import win32pipe
import win32process
import win32security

from ....core.errors import ChopperError, Code

CREATE_NO_WINDOW = 0x08000000
CREATE_SUSPENDED = 0x00000004
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_TERMINATE = 0x0001
SYNCHRONIZE = 0x00100000
SPAWN_TIMEOUT_MS = 30_000
MAX_IMAGE_PATH = 32768

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.OpenProcess.argtypes = (wt.DWORD, wt.BOOL, wt.DWORD)
_kernel32.OpenProcess.restype = wt.HANDLE
_kernel32.QueryFullProcessImageNameW.argtypes = (
    wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)
)
_kernel32.QueryFullProcessImageNameW.restype = wt.BOOL
_kernel32.CloseHandle.argtypes = (wt.HANDLE,)
_kernel32.CloseHandle.restype = wt.BOOL
_kernel32.WaitForSingleObject.argtypes = (wt.HANDLE, wt.DWORD)
_kernel32.WaitForSingleObject.restype = wt.DWORD
_kernel32.GetExitCodeProcess.argtypes = (wt.HANDLE, ctypes.POINTER(wt.DWORD))
_kernel32.GetExitCodeProcess.restype = wt.BOOL
_kernel32.InitializeProcThreadAttributeList.argtypes = (ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.POINTER(ctypes.c_size_t))
_kernel32.InitializeProcThreadAttributeList.restype = wt.BOOL
_kernel32.UpdateProcThreadAttribute.argtypes = (ctypes.c_void_p, wt.DWORD, ctypes.c_size_t, ctypes.c_void_p,
                                                ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p)
_kernel32.UpdateProcThreadAttribute.restype = wt.BOOL
_kernel32.DeleteProcThreadAttributeList.argtypes = (ctypes.c_void_p,)
_kernel32.DeleteProcThreadAttributeList.restype = None
_kernel32.CreateProcessW.argtypes = (wt.LPCWSTR, wt.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wt.BOOL, wt.DWORD,
                                     ctypes.c_void_p, wt.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p)
_kernel32.CreateProcessW.restype = wt.BOOL


def desktop_path(desktop_name: str) -> str:
    return rf"WinSta0\{desktop_name}"


def _command_line(argv: list[str]) -> tuple[str | None, str]:
    if not argv:
        raise ChopperError(Code.WINDOW, "argv must not be empty")
    app_name = argv[0] if Path(argv[0]).is_absolute() and Path(argv[0]).exists() else None
    return app_name, subprocess.list2cmdline(argv)


def create_kill_on_close_job():
    """A Job Object that kills every process still in it when its last handle
    closes. The worker holds the only handle, so when the worker exits every app
    the session launched (and their children) is terminated. Keep the returned
    handle object alive for the worker's lifetime; dropping it triggers the kill.
    """
    job = win32job.CreateJobObject(None, "")
    info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
    return job


def launch(
    argv: list[str],
    desktop_name: str,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    job=None,
) -> tuple[int, int]:
    """Launch argv on desktop_name. Returns (process_handle, launcher_pid).

    The launcher PID is not necessarily the PID that owns the resulting
    window; discover windows by HWND and track both. When `job` is given the
    process starts suspended, is assigned to the job, then resumed, so job
    cleanup reaches windowless and delegated processes WM_CLOSE cannot.
    """
    startup = win32process.STARTUPINFO()
    startup.lpDesktop = desktop_path(desktop_name)
    app_name, command_line = _command_line(argv)
    flags = CREATE_SUSPENDED if job is not None else 0

    process_handle = thread_handle = None
    try:
        process_handle, thread_handle, pid, _tid = win32process.CreateProcess(
            app_name, command_line, None, None, False, flags, env, cwd, startup
        )
        if job is not None:
            try:
                win32job.AssignProcessToJobObject(job, process_handle)
            except Exception:
                pass  # already in a non-nestable job, or broke away: still resume and run
            win32process.ResumeThread(thread_handle)
        return int(process_handle.Detach()), int(pid)
    except Exception as exc:
        raise ChopperError(
            Code.WINDOW,
            f"CreateProcess failed for {command_line!r} on {startup.lpDesktop!r}",
            reason=f"{type(exc).__name__}: {exc}",
        ) from exc
    finally:
        if thread_handle:
            win32api.CloseHandle(thread_handle)


def image_name(pid: int) -> str:
    """Lower-cased executable file name for pid, or '' if it cannot be queried."""
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(MAX_IMAGE_PATH)
        size = wt.DWORD(MAX_IMAGE_PATH)
        if not _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        return buf.value.rsplit("\\", 1)[-1].lower()
    finally:
        _kernel32.CloseHandle(handle)


@dataclass
class PipedProcess:
    process_handle: int
    pid: int
    stdin: BinaryIO
    stdout: BinaryIO
    desktop_name: str


# Child pipe ends are inheritable and CreateProcess inherits every inheritable handle: two launches at once would
# leak each other's pipes, and a worker's EOF would never arrive. One launch at a time (parallel sessions, B6).
_LAUNCH_LOCK = threading.Lock()


def launch_with_pipes(
    argv: list[str],
    desktop_name: str,
    stderr_path: Path,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    detached: bool = False,
) -> PipedProcess:
    """Launch argv on desktop_name with stdin/stdout pipes for JSONL IPC.

    stderr goes to a file so a chatty child can never block the IPC channel. detached: started through a helper that
    exits at once, so the child is not a descendant of this process and a tree kill of it (an agent CLI shutting its
    MCP server down with taskkill /T) cannot reach a screen handed over to the user.
    """
    with _LAUNCH_LOCK:
        return _launch_with_pipes(argv, desktop_name, stderr_path, cwd, env, detached)


def _launch_with_pipes(argv: list[str], desktop_name: str, stderr_path: Path, cwd: str | None,
                       env: dict[str, str] | None, detached: bool) -> PipedProcess:
    sa = win32security.SECURITY_ATTRIBUTES()
    sa.bInheritHandle = True

    child_stdin_r = parent_stdin_w = None
    parent_stdout_r = child_stdout_w = None
    child_stderr = None
    thread_handle = None
    try:
        child_stdin_r, parent_stdin_w = win32pipe.CreatePipe(sa, 0)
        parent_stdout_r, child_stdout_w = win32pipe.CreatePipe(sa, 0)
        win32api.SetHandleInformation(parent_stdin_w, win32con.HANDLE_FLAG_INHERIT, 0)
        win32api.SetHandleInformation(parent_stdout_r, win32con.HANDLE_FLAG_INHERIT, 0)

        stderr_path.parent.mkdir(parents=True, exist_ok=True)
        child_stderr = win32file.CreateFile(
            str(stderr_path),
            win32file.GENERIC_WRITE,
            win32file.FILE_SHARE_READ | win32file.FILE_SHARE_WRITE,
            sa,
            win32file.CREATE_ALWAYS,
            win32file.FILE_ATTRIBUTE_NORMAL,
            None,
        )

        std = (int(child_stdin_r), int(child_stdout_w), int(child_stderr))
        app_name, command_line = _command_line(argv)
        if detached:
            process_handle, pid = _spawn_detached(app_name, command_line, desktop_name, env, cwd, std)
        else:
            process_handle, pid = _create_with_handles(app_name, command_line, desktop_path(desktop_name), env, cwd, std)

        return PipedProcess(
            process_handle=process_handle,
            pid=int(pid),
            stdin=os.fdopen(msvcrt.open_osfhandle(parent_stdin_w.Detach(), 0), "wb", 0),
            stdout=os.fdopen(msvcrt.open_osfhandle(parent_stdout_r.Detach(), 0), "rb", 0),
            desktop_name=desktop_name,
        )
    except Exception as exc:
        for handle in (parent_stdin_w, parent_stdout_r):
            _safe_close(handle)
        raise ChopperError(
            Code.WINDOW,
            f"could not launch worker on {desktop_path(desktop_name)!r}",
            reason=f"{type(exc).__name__}: {exc}",
        ) from exc
    finally:
        # Child ends must be closed in the parent or reads never see EOF.
        for handle in (child_stdin_r, child_stdout_w, child_stderr, thread_handle):
            _safe_close(handle)


class _StartupInfoEx(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("lpReserved", wt.LPWSTR), ("lpDesktop", wt.LPWSTR), ("lpTitle", wt.LPWSTR),
                ("dwX", wt.DWORD), ("dwY", wt.DWORD), ("dwXSize", wt.DWORD), ("dwYSize", wt.DWORD),
                ("dwXCountChars", wt.DWORD), ("dwYCountChars", wt.DWORD), ("dwFillAttribute", wt.DWORD),
                ("dwFlags", wt.DWORD), ("wShowWindow", wt.WORD), ("cbReserved2", wt.WORD),
                ("lpReserved2", ctypes.c_void_p), ("hStdInput", wt.HANDLE), ("hStdOutput", wt.HANDLE),
                ("hStdError", wt.HANDLE), ("lpAttributeList", ctypes.c_void_p)]


class _ProcessInformation(ctypes.Structure):
    _fields_ = [("hProcess", wt.HANDLE), ("hThread", wt.HANDLE), ("dwProcessId", wt.DWORD), ("dwThreadId", wt.DWORD)]


_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
_STARTF_USESTDHANDLES = 0x00000100


def _create_with_handles(app_name: str | None, command_line: str, desktop: str, env: dict[str, str] | None,
                         cwd: str | None, std: tuple[int, int, int]) -> tuple[int, int]:
    """CreateProcess that inherits exactly the child's three std handles (PROC_THREAD_ATTRIBUTE_HANDLE_LIST), never
    the parent's own stdio: a worker can outlive its controller (handed-over screens) and must not hold its pipes."""
    k32 = _kernel32
    size = ctypes.c_size_t()
    k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
    attrs = ctypes.create_string_buffer(size.value)
    if not k32.InitializeProcThreadAttributeList(attrs, 1, 0, ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        handles = (wt.HANDLE * 3)(*std)
        if not k32.UpdateProcThreadAttribute(attrs, 0, ctypes.c_size_t(_PROC_THREAD_ATTRIBUTE_HANDLE_LIST),
                                             handles, ctypes.sizeof(handles), None, None):
            raise ctypes.WinError(ctypes.get_last_error())
        si = _StartupInfoEx()
        si.cb = ctypes.sizeof(si)
        si.lpDesktop = desktop
        si.dwFlags = _STARTF_USESTDHANDLES
        si.hStdInput, si.hStdOutput, si.hStdError = std
        si.lpAttributeList = ctypes.cast(attrs, ctypes.c_void_p)
        block = ctypes.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in env.items()) + "\0") if env else None
        cmd = ctypes.create_unicode_buffer(command_line)
        pi = _ProcessInformation()
        flags = CREATE_NO_WINDOW | _EXTENDED_STARTUPINFO_PRESENT | (_CREATE_UNICODE_ENVIRONMENT if env else 0)
        if not k32.CreateProcessW(app_name, cmd, None, None, True, flags, block, cwd, ctypes.byref(si), ctypes.byref(pi)):
            raise ctypes.WinError(ctypes.get_last_error())
        k32.CloseHandle(pi.hThread)
        return int(pi.hProcess), int(pi.dwProcessId)
    finally:
        k32.DeleteProcThreadAttributeList(attrs)


def _spawn_detached(app_name: str | None, command_line: str, desktop_name: str, env: dict[str, str] | None,
                    cwd: str | None, std: tuple[int, int, int]) -> tuple[int, int]:
    """Run winapi/spawn.py, which inherits the three std handles, creates the real child with them and exits with its
    pid as exit code; then open the child by pid."""
    import json
    import sys

    helper = [sys.executable, "-m", "chopper.surfaces.desktop.winapi.spawn",
              json.dumps({"app": app_name, "cmd": command_line, "desktop": desktop_path(desktop_name), "cwd": cwd,
                          "std": list(std)})]
    happ, hcmd = _command_line(helper)
    hproc, _ = _create_with_handles(happ, hcmd, desktop_path(desktop_name), env, cwd, std)
    try:
        if _kernel32.WaitForSingleObject(hproc, SPAWN_TIMEOUT_MS) != 0:
            raise ChopperError(Code.WINDOW, "worker spawn helper did not finish")
        code = wt.DWORD()
        _kernel32.GetExitCodeProcess(hproc, ctypes.byref(code))
    finally:
        _kernel32.CloseHandle(hproc)
    pid = int(code.value)
    if pid <= 4:  # the helper failed (its traceback is in the stderr file)
        raise ChopperError(Code.WINDOW, "worker spawn helper failed", exit_code=pid)
    handle = _kernel32.OpenProcess(SYNCHRONIZE | PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    return int(handle), pid


def _safe_close(handle) -> None:
    if handle is None:
        return
    try:
        handle.Close()
    except Exception:
        pass
