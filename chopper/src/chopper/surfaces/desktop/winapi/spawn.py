"""Spawn helper for detached desktop workers (process.launch_with_pipes(detached=True)): creates the real child with
the std handles this helper inherited, then exits with the child's pid as its exit code, so the child's parent is gone."""
import json
import sys

from .process import _create_with_handles, _kernel32


def main() -> int:
    a = json.loads(sys.argv[1])
    handle, pid = _create_with_handles(a["app"], a["cmd"], a["desktop"], None, a["cwd"], tuple(a["std"]))
    _kernel32.CloseHandle(handle)
    return pid


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"spawn failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
