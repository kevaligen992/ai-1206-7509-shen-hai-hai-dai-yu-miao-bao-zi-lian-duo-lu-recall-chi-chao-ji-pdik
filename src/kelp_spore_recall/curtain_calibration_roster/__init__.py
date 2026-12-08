"""Public facade for curtain_calibration_roster subpackage."""

from kelp_spore_recall.curtain_calibration_roster.contracts import (
    ROSTER_LIFECYCLE_STATUSES,
    ROSTER_STATUS_ACTIVE,
    ROSTER_STATUS_BATCH_WIDE_HOLD,
    ROSTER_STATUS_EMPTY,
    ROSTER_STATUS_INVALIDATED,
    ROSTER_STATUS_ISOLATED_REMOVAL,
    SCOPE_BATCH_WIDE,
    SCOPE_ISOLATED,
    SCOPE_NONE,
    CalibrationRoster,
    HydrologyThresholds,
    RosterEntry,
)
from kelp_spore_recall.curtain_calibration_roster.service import (
    CurtainCalibrationRosterService,
    build_roster_entry,
    classify_deviation_scope,
    compute_batch_fingerprint,
)

__all__ = [
    "ROSTER_LIFECYCLE_STATUSES",
    "ROSTER_STATUS_ACTIVE",
    "ROSTER_STATUS_BATCH_WIDE_HOLD",
    "ROSTER_STATUS_EMPTY",
    "ROSTER_STATUS_INVALIDATED",
    "ROSTER_STATUS_ISOLATED_REMOVAL",
    "SCOPE_BATCH_WIDE",
    "SCOPE_ISOLATED",
    "SCOPE_NONE",
    "CalibrationRoster",
    "CurtainCalibrationRosterService",
    "HydrologyThresholds",
    "RosterEntry",
    "build_roster_entry",
    "classify_deviation_scope",
    "compute_batch_fingerprint",
]
