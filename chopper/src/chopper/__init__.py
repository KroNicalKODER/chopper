__version__ = "0.1.3"

from .core import privacy

privacy.apply()  # before any SDK is imported; children inherit it (core/privacy.py)
