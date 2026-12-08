"""Contracts for the pre-quota spore-curtain calibration roster and hydrology deviation scope."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# The roster was generated but no candidate breached the hydrology envelope.
ROSTER_STATUS_ACTIVE = "ACTIVE"
# Hydrology deviations were limited to isolated lots; only those lots were withdrawn.
ROSTER_STATUS_ISOLATED_REMOVAL = "ISOLATED_REMOVAL"
# Deviations were batch-wide; the whole batch is held and must not be split for dispatch.
ROSTER_STATUS_BATCH_WIDE_HOLD = "BATCH_WIDE_HOLD"
# No quarantine-allowed candidate remained when the roster was checked out.
ROSTER_STATUS_EMPTY = "EMPTY"
# The roster was checked out under a policy revision that has since been published/rolled back.
ROSTER_STATUS_INVALIDATED = "INVALIDATED_VERSION"

ROSTER_LIFECYCLE_STATUSES: frozenset[str] = frozenset(
    {
        ROSTER_STATUS_ACTIVE,
        ROSTER_STATUS_ISOLATED_REMOVAL,
        ROSTER_STATUS_BATCH_WIDE_HOLD,
        ROSTER_STATUS_EMPTY,
        ROSTER_STATUS_INVALIDATED,
    }
)

# Deviation impact scope emitted by the batch-wide classifier.
SCOPE_NONE = "NONE"
SCOPE_ISOLATED = "ISOLATED"
SCOPE_BATCH_WIDE = "BATCH_WIDE"


@dataclass(frozen=True)
class HydrologyThresholds:
    """Hydrology tolerances applied when comparing recalled lots against the requested conditions."""

    sst_tolerance_c: float = 2.0
    salinity_tolerance_psu: float = 1.5
    depth_tolerance_m: float = 2.5
    batch_wide_deviation_ratio: float = 0.5

    @classmethod
    def from_policy_payload(cls, payload: dict[str, Any]) -> "HydrologyThresholds":
        return cls(
            sst_tolerance_c=float(payload.get("hydrology_sst_tolerance_c", 2.0)),
            salinity_tolerance_psu=float(payload.get("hydrology_salinity_tolerance_psu", 1.5)),
            depth_tolerance_m=float(payload.get("hydrology_depth_tolerance_m", 2.5)),
            batch_wide_deviation_ratio=float(payload.get("hydrology_batch_wide_ratio", 0.5)),
        )

    def to_dict(self) -> dict[str, float]:
        return {
            "sst_tolerance_c": self.sst_tolerance_c,
            "salinity_tolerance_psu": self.salinity_tolerance_psu,
            "depth_tolerance_m": self.depth_tolerance_m,
            "batch_wide_deviation_ratio": self.batch_wide_deviation_ratio,
        }


@dataclass(frozen=True)
class RosterEntry:
    """One calibration line for a recalled lot, carrying hydrology gaps and the withdrawal decision."""

    curtain_id: str
    nursery_id: str
    sea_area: str
    cultivar: str
    sst_gap_c: float
    salinity_gap_psu: float
    depth_gap_m: float
    within_hydrology: bool
    withdrawn: bool
    deviation_reasons: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "curtain_id": self.curtain_id,
            "nursery_id": self.nursery_id,
            "sea_area": self.sea_area,
            "cultivar": self.cultivar,
            "sst_gap_c": round(self.sst_gap_c, 6),
            "salinity_gap_psu": round(self.salinity_gap_psu, 6),
            "depth_gap_m": round(self.depth_gap_m, 6),
            "within_hydrology": self.within_hydrology,
            "withdrawn": self.withdrawn,
            "deviation_reasons": list(self.deviation_reasons),
        }


@dataclass(frozen=True)
class CalibrationRoster:
    """Deterministic, version-bound calibration checklist produced before quota allocation."""

    roster_id: str
    fingerprint: str
    request_id: str
    status: str
    deviation_scope: str
    config_hash: str
    revision: int
    total_candidates: int
    retained_count: int
    withdrawn_count: int
    deviation_ratio: float
    entries: tuple[RosterEntry, ...] = field(default_factory=tuple)
    retained_ids: tuple[str, ...] = field(default_factory=tuple)
    withdrawn_ids: tuple[str, ...] = field(default_factory=tuple)
    thresholds: HydrologyThresholds = field(default_factory=HydrologyThresholds)
    reason: str = ""
    signed_at_utc: str = ""
    cache_hit: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "roster_id": self.roster_id,
            "fingerprint": self.fingerprint,
            "request_id": self.request_id,
            "status": self.status,
            "deviation_scope": self.deviation_scope,
            "config_hash": self.config_hash,
            "revision": self.revision,
            "total_candidates": self.total_candidates,
            "retained_count": self.retained_count,
            "withdrawn_count": self.withdrawn_count,
            "deviation_ratio": round(self.deviation_ratio, 6),
            "entries": [entry.to_dict() for entry in self.entries],
            "retained_ids": list(self.retained_ids),
            "withdrawn_ids": list(self.withdrawn_ids),
            "thresholds": self.thresholds.to_dict(),
            "reason": self.reason,
            "signed_at_utc": self.signed_at_utc,
            "cache_hit": self.cache_hit,
        }
