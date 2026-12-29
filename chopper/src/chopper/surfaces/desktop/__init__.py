"""Desktop surface. Everything outside this folder takes `sessions` from here: only Windows has a backend yet."""
from ...core.osys import WINDOWS as AVAILABLE

__all__ = ["AVAILABLE", "sessions"]


def __getattr__(name: str):  # on first use: the worker and its helpers import this package too and must start fast
    if name != "sessions":
        raise AttributeError(name)
    from importlib import import_module
    return import_module(".session" if AVAILABLE else ".absent", __name__)
