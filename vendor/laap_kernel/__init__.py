"""LAAP -- Living-Application Agent Protocol.

``laap`` holds the protocol's reference implementation. ``laap_kernel.agi`` is the
cognitive kernel (this repository). The baseline repository keeps its legacy
agent modules beside it under the same top-level package, so ``laap`` is a
pkgutil-style namespace: two ``laap`` directories on ``sys.path`` merge instead
of one shadowing the other.
"""

from pkgutil import extend_path

__path__ = extend_path(__path__, __name__)  # type: ignore[name-defined]

__all__ = ["__path__"]
