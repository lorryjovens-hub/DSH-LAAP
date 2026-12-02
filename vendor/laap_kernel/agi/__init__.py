"""The cognitive kernel: a persistent runtime, a subjectivity kernel, a governed body.

Layout::

    laap_kernel.agi.kernel       state, event log, transition gate, invariants, the loop
    laap_kernel.agi.subjectivity identity, autobiography, self-model, agency boundary
    laap_kernel.agi.memory       life history and consolidation
    laap_kernel.agi.motivation   PSI needs and dynamic goals
    laap_kernel.agi.planning     planner and recovery policy
    laap_kernel.agi.world        bridge to an external world model
    laap_kernel.agi.embodiment   capability / action / observation protocol
    laap_kernel.agi.governance   permissions, decision policy, safety budget
    laap_kernel.agi.evolution    safe recursive self-improvement
    laap_kernel.agi.integration  legacy LAAP and WhaleMind adapters
    laap_kernel.agi.runtime      the host-facing runtime facade

Importing this package imports nothing heavy: the kernel itself is loaded
lazily from ``laap_kernel.agi.kernel``.
"""

from laap_kernel.agi.version import KERNEL_VERSION

__version__ = KERNEL_VERSION

__all__ = ["KERNEL_VERSION", "__version__"]
