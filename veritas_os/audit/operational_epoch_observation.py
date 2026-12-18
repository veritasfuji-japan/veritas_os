"""Read-only epoch observation against independently supplied exact anchors.

This observes local separately retained state, not a live revocation service.
No adoption, repair, fallback, clock authentication or authority is added.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from veritas_os.audit.durable_epoch_store import _records
from veritas_os.audit.durable_head_history import _connect
from veritas_os.audit.freshness_bound_snapshot import _number
from veritas_os.audit.independent_pin_adoption import _require_distinct
from veritas_os.audit.trust_epoch_pins import TrustEpochAnchor, TrustEpochError


@dataclass(frozen=True)
class OperationalEpochContext:
    """Independent exact epoch pin and the two observation sources."""

    source_path: Path
    retained_path: Path
    anchor: TrustEpochAnchor
    max_epoch_age_seconds: int

    def __post_init__(self) -> None:
        if (
            not isinstance(self.source_path, Path) or not self.source_path.is_absolute()
            or not isinstance(self.retained_path, Path) or not self.retained_path.is_absolute()
            or self.source_path == self.retained_path
            or type(self.anchor) is not TrustEpochAnchor
            or not _number(self.max_epoch_age_seconds, 1)
        ):
            raise TrustEpochError("epoch_observation_configuration_invalid")


def read_observed_epoch_records(context: OperationalEpochContext) -> tuple[bytes, ...]:
    """Read both exact histories anew, retaining no cache or positive seal.

    Both files must match the external current pin, not merely each other.
    Read transactions do not constitute a distributed atomic snapshot.
    Revoked records can be read; the current-profile verifier must refuse them.
    """
    if type(context) is not OperationalEpochContext:
        raise TrustEpochError("epoch_observation_configuration_invalid")
    _require_distinct(context.source_path, context.retained_path)
    with closing(_connect(context.source_path, writing=False)) as source, closing(
        _connect(context.retained_path, writing=False)
    ) as retained:
        source.execute("BEGIN")
        retained.execute("BEGIN")
        first = _records(source, context.anchor)
        second = _records(retained, context.anchor)
        if first != second:
            raise TrustEpochError("observed_epoch_histories_mismatch")
        source.commit()
        retained.commit()
    return first
