"""D-056 BE-0: the OES contract version gate (design note §3.1).

NBIRTH ``Contract/Version`` is stored raw on ``SimulationSession.contract_version``
and parsed on read, from the result's own session. ``tcl-002.5`` means "Godot
applies D-056 skips"; a session below it must never feed skip-only metrics into
the skip store. ``tcl-002.4`` stays supported until BE-4, which makes
``supports_skip_results`` the one place to tighten.
"""

import re

# Strict ASCII on the stripped value; ``re.ASCII`` keeps non-ASCII digits out.
_VERSION_RE = re.compile(r"tcl-([0-9]+)\.([0-9]+)", re.ASCII)

# Majors OES accepts in an NBIRTH. An NBIRTH with another parseable major is dropped.
SUPPORTED_MAJORS = frozenset({2})

# What a session counts as when the version is missing or unparseable.
LEGACY_VERSION = (2, 4)
# First version whose simulator applies D-056 skips.
SKIP_MIN_VERSION = (2, 5)

# D-128 B: first version whose simulator publishes Command/Result/BlockCheck on
# an accepted RTG leg's ``started`` ("<RTG block>=<move block>"). Optional and
# informational: OES applies the result as before and keeps the value in
# ``CommandResultReceipt.raw_metrics``; there is no version gate on it.
BLOCK_CHECK_MIN_VERSION = (2, 6)
BLOCK_CHECK_METRIC = "Command/Result/BlockCheck"

# Receipt reason for a result that carries a skip-only metric in a session below 002.5 (C6).
UNSUPPORTED_VERSION_REASON = "synthetic_unsupported_version"

# Every skip-only result metric (§3.2). Presence by name is enough: a result with
# ``Synthetic=false`` but a ``SkipId`` must not reach the skip store either.
SKIP_ONLY_METRICS = (
    "Command/Result/Synthetic",
    "Command/Result/SkipReason",
    "Command/Result/SkipDetail",
    "Command/Result/SkipWait",
    "Command/Result/SkippedStep",
    "Command/Result/SkipId",
    "Command/Result/SkippedCommandId",
    "Command/Result/StuckSinceMs",
)


def parse_contract_version(raw):
    """``(major, minor)`` as integers, or ``None`` when missing or unparseable.

    ``tcl-002.10`` is greater than ``tcl-002.5`` (integers, not strings). A
    suffix (``tcl-002.5-rc1``), upper case (``TCL-002.5``), a missing minor or a
    non-ASCII digit is unparseable.
    """
    if raw is None:
        return None
    match = _VERSION_RE.fullmatch(str(raw).strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def effective_version(raw):
    """The version a session counts as: the parsed value, else ``tcl-002.4``."""
    return parse_contract_version(raw) or LEGACY_VERSION


def session_version(session):
    """Effective version of ``session``; a result with no session counts as 002.4."""
    if session is None:
        return LEGACY_VERSION
    return effective_version(session.contract_version)


def supports_skip_results(session):
    return session_version(session) >= SKIP_MIN_VERSION


def skip_only_metrics_in(metrics):
    """The skip-only metric names present in ``metrics``, in contract order."""
    return [name for name in SKIP_ONLY_METRICS if name in metrics]


def block_check_of(receipt):
    """D-128 B: the recorded RTG block-check pass of a result receipt, else None.

    ``"BLOCK01=BLOCK01"`` means Godot checked the leg's block and it passed; None
    means the result carries no check (any result other than an RTG ``started``,
    or a simulator below tcl-002.6).
    """
    if receipt is None:
        return None
    value = (receipt.raw_metrics or {}).get(BLOCK_CHECK_METRIC)
    return str(value) if value not in (None, "") else None
