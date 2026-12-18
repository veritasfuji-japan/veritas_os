"""Compose fresh signed status with separately retained epoch history.

No cached status, automatic adoption, or activation. Each observation
requires a new provider challenge and exact local history before/after.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from veritas_os.audit.operational_epoch_observation import (
    OperationalEpochContext,
    read_observed_epoch_records,
)
from veritas_os.audit.signed_epoch_status import (
    EpochStatusError,
    EpochStatusObservation,
    EpochStatusPolicy,
    make_epoch_status_observer,
)


@dataclass(frozen=True)
class EpochStatusSource:
    """Independently configured status signer and raw response transport."""

    policy: EpochStatusPolicy
    request_status: Callable[[str, str], bytes]

    def __post_init__(self) -> None:
        if type(self.policy) is not EpochStatusPolicy or not callable(self.request_status):
            raise EpochStatusError("epoch_status_source_invalid")


def observe_authenticated_epoch(
    context: OperationalEpochContext, source: EpochStatusSource,
) -> tuple[tuple[bytes, ...], EpochStatusObservation]:
    """Re-read both pinned histories around one fresh status assertion.

    The caller must verify UTC validity and role/profile bindings using
    the interval extended over this entire observation. No reusable seal.
    """
    if type(source) is not EpochStatusSource:
        raise EpochStatusError("epoch_status_source_invalid")
    records = read_observed_epoch_records(context)
    observe = make_epoch_status_observer(
        policy=source.policy, anchor=context.anchor, records=records,
        request_status=source.request_status,
    )
    assertion = observe()
    if read_observed_epoch_records(context) != records:
        raise EpochStatusError("epoch_status_history_changed")
    return records, assertion
