"""Exception taxonomy for the LAAP cognitive kernel."""

from __future__ import annotations

from typing import Iterable, List, Union


class KernelError(Exception):
    """Base class for every error raised by the kernel."""


class ConfigError(KernelError):
    """Invalid configuration, policy or constructor argument."""


class LifecycleError(KernelError):
    """The requested operation is not legal in the current lifecycle state."""


class IdentityConflictError(KernelError):
    """A state directory already belongs to a different agent."""


class ContinuityError(KernelError):
    """The event log and the in-memory state disagree, or another writer touched the log."""


class TransitionRejected(KernelError):
    """A transition was refused by the invariant gate.

    ``reasons`` is always a list of strings; passing a single string is a
    convenience that becomes a one-element list.
    """

    def __init__(self, reasons: Union[str, Iterable[str]]) -> None:
        self.reasons: List[str] = [reasons] if isinstance(reasons, str) else list(reasons)
        super().__init__("; ".join(self.reasons) or "transition rejected")


class GovernanceError(KernelError):
    """An action was blocked by governance or lacks a valid confirmation."""

    def __init__(self, reasons: Union[str, Iterable[str]]) -> None:
        self.reasons: List[str] = [reasons] if isinstance(reasons, str) else list(reasons)
        super().__init__("; ".join(self.reasons) or "governance error")
