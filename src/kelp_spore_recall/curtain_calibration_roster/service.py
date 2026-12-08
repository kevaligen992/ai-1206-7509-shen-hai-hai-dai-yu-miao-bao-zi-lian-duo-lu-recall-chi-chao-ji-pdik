"""Pre-quota calibration roster service with hydrology deviation scoping, version isolation, and idempotent checkout."""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Sequence

from kelp_spore_recall.curtain_calibration_roster.contracts import (
    ROSTER_STATUS_BATCH_WIDE_HOLD,
    ROSTER_STATUS_EMPTY,
    ROSTER_STATUS_INVALIDATED,
    ROSTER_STATUS_ISOLATED_REMOVAL,
    ROSTER_STATUS_ACTIVE,
    SCOPE_BATCH_WIDE,
    SCOPE_ISOLATED,
    SCOPE_NONE,
    CalibrationRoster,
    HydrologyThresholds,
    RosterEntry,
)
from kelp_spore_recall.kelp_multi_recall.contracts import MultiRecallCandidate
from kelp_spore_recall.spore_query_intake.contracts import NormalizedSporeQuery


def compute_batch_fingerprint(
    query: NormalizedSporeQuery,
    candidates: Sequence[MultiRecallCandidate],
    thresholds: HydrologyThresholds,
    config_hash: str,
) -> str:
    """Compute the deterministic batch fingerprint covering request parameters, candidate set, and tolerances.

    The request_id is deliberately excluded: retries and concurrent submissions carrying the same
    business parameters must resolve to the same fingerprint and therefore the same roster.
    """
    canonical = {
        "config_hash": config_hash,
        "query": {
            "sea_area_code": query.sea_area_code,
            "cultivar_code": query.cultivar_code,
            "sst_c": round(float(query.sst_c), 6),
            "salinity_psu": round(float(query.salinity_psu), 6),
            "raft_depth_m": round(float(query.raft_depth_m), 6),
            "requested_quota": int(query.requested_quota),
            "observed_at_utc": query.observed_at_utc,
            "keywords": sorted(query.keywords),
        },
        "candidate_ids": sorted({cand.lot.curtain_id for cand in candidates}),
        "candidate_snapshots": sorted(
            (
                (
                    cand.lot.curtain_id,
                    round(float(cand.lot.sst_c), 6),
                    round(float(cand.lot.ideal_salinity_psu), 6),
                    round(float(cand.lot.raft_depth_m), 6),
                )
                for cand in candidates
            ),
            key=lambda item: item[0],
        ),
        "thresholds": thresholds.to_dict(),
    }
    encoded = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_roster_entry(
    candidate: MultiRecallCandidate,
    query: NormalizedSporeQuery,
    thresholds: HydrologyThresholds,
) -> RosterEntry:
    """Evaluate one recalled lot against the requested hydrology envelope."""
    lot = candidate.lot
    sst_gap = abs(float(lot.sst_c) - float(query.sst_c))
    salinity_gap = abs(float(lot.ideal_salinity_psu) - float(query.salinity_psu))
    depth_gap = abs(float(lot.raft_depth_m) - float(query.raft_depth_m))

    reasons: list[str] = []
    if sst_gap > thresholds.sst_tolerance_c:
        reasons.append(
            f"SST_GAP:{sst_gap:.3f}C exceeds tolerance {thresholds.sst_tolerance_c:.3f}C"
        )
    if salinity_gap > thresholds.salinity_tolerance_psu:
        reasons.append(
            f"SALINITY_GAP:{salinity_gap:.3f}PSU exceeds tolerance {thresholds.salinity_tolerance_psu:.3f}PSU"
        )
    if depth_gap > thresholds.depth_tolerance_m:
        reasons.append(
            f"DEPTH_GAP:{depth_gap:.3f}m exceeds tolerance {thresholds.depth_tolerance_m:.3f}m"
        )

    within = not reasons
    return RosterEntry(
        curtain_id=lot.curtain_id,
        nursery_id=lot.nursery_id,
        sea_area=lot.sea_area,
        cultivar=lot.cultivar,
        sst_gap_c=sst_gap,
        salinity_gap_psu=salinity_gap,
        depth_gap_m=depth_gap,
        within_hydrology=within,
        withdrawn=not within,
        deviation_reasons=tuple(reasons),
    )


def classify_deviation_scope(
    total_candidates: int,
    withdrawn_count: int,
    thresholds: HydrologyThresholds,
) -> str:
    """Decide whether hydrology deviations are absent, isolated, or batch-wide."""
    if total_candidates <= 0 or withdrawn_count <= 0:
        return SCOPE_NONE
    ratio = withdrawn_count / total_candidates
    if withdrawn_count >= total_candidates or ratio >= thresholds.batch_wide_deviation_ratio:
        return SCOPE_BATCH_WIDE
    return SCOPE_ISOLATED


class CurtainCalibrationRosterService:
    """Issues idempotent, version-bound calibration rosters and isolates them on policy changes."""

    def __init__(self, active_config_hash: str = "init") -> None:
        self.active_config_hash = active_config_hash
        self._lock = threading.RLock()
        self._fingerprint_index: dict[str, str] = {}
        self._roster_registry: dict[str, CalibrationRoster] = {}
        self._sequence = 0
        self.hits = 0
        self.misses = 0

    def invalidate_cache(self, new_config_hash: str) -> int:
        """Quarantine every roster signed under the previous policy revision and clear idempotency index."""
        with self._lock:
            isolated = 0
            for roster_id, roster in self._roster_registry.items():
                if roster.status != ROSTER_STATUS_INVALIDATED:
                    isolated += 1
                    self._roster_registry[roster_id] = replace(
                        roster, status=ROSTER_STATUS_INVALIDATED
                    )
            self._fingerprint_index.clear()
            self.active_config_hash = new_config_hash
            return isolated

    def cache_stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "active_config_hash": self.active_config_hash,
                "active_fingerprints": len(self._fingerprint_index),
                "registry_entries": len(self._roster_registry),
                "hits": self.hits,
                "misses": self.misses,
            }

    def get_roster(self, roster_id: str) -> CalibrationRoster | None:
        with self._lock:
            return self._roster_registry.get(roster_id)

    def list_rosters(
        self,
        status: str | None = None,
        config_hash: str | None = None,
    ) -> list[CalibrationRoster]:
        with self._lock:
            rosters = list(self._roster_registry.values())
        if status is not None:
            target_status = status.strip().upper()
            rosters = [roster for roster in rosters if roster.status == target_status]
        if config_hash is not None:
            target_hash = config_hash.strip()
            rosters = [roster for roster in rosters if roster.config_hash == target_hash]
        return rosters

    def checkout_roster(
        self,
        query: NormalizedSporeQuery,
        candidates: Sequence[MultiRecallCandidate],
        config_hash: str,
        revision: int,
        thresholds: HydrologyThresholds | None = None,
        signed_at_utc: str | None = None,
    ) -> CalibrationRoster:
        """Return the single roster for a batch fingerprint, creating it once on first checkout."""
        cfg = thresholds or HydrologyThresholds()
        fingerprint = compute_batch_fingerprint(query, candidates, cfg, config_hash)

        with self._lock:
            existing_id = self._fingerprint_index.get(fingerprint)
            if existing_id is not None:
                existing = self._roster_registry.get(existing_id)
                if existing is not None and existing.status != ROSTER_STATUS_INVALIDATED:
                    self.hits += 1
                    return replace(existing, cache_hit=True)

            self.misses += 1
            self._sequence += 1
            seq = self._sequence
            roster = self._build_roster(
                query=query,
                candidates=candidates,
                config_hash=config_hash,
                revision=revision,
                thresholds=cfg,
                fingerprint=fingerprint,
                sequence=seq,
                signed_at_utc=signed_at_utc,
            )
            self._roster_registry[roster.roster_id] = roster
            self._fingerprint_index[fingerprint] = roster.roster_id
            return roster

    @staticmethod
    def _build_roster(
        query: NormalizedSporeQuery,
        candidates: Sequence[MultiRecallCandidate],
        config_hash: str,
        revision: int,
        thresholds: HydrologyThresholds,
        fingerprint: str,
        sequence: int,
        signed_at_utc: str | None,
    ) -> CalibrationRoster:
        timestamp = signed_at_utc or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        roster_id = f"RSTR-{fingerprint[:12].upper()}-{sequence:04d}"

        # Deduplicate candidate lots defensively so a batch never repeats entries for one curtain.
        unique_candidates: dict[str, MultiRecallCandidate] = {}
        for candidate in candidates:
            unique_candidates.setdefault(candidate.lot.curtain_id, candidate)
        ordered_candidates = sorted(unique_candidates.values(), key=lambda item: item.lot.curtain_id)

        if not ordered_candidates:
            return CalibrationRoster(
                roster_id=roster_id,
                fingerprint=fingerprint,
                request_id=query.request_id,
                status=ROSTER_STATUS_EMPTY,
                deviation_scope=SCOPE_NONE,
                config_hash=config_hash,
                revision=revision,
                total_candidates=0,
                retained_count=0,
                withdrawn_count=0,
                deviation_ratio=0.0,
                entries=(),
                retained_ids=(),
                withdrawn_ids=(),
                thresholds=thresholds,
                reason="no quarantine-allowed candidate remained for calibration roster checkout",
                signed_at_utc=timestamp,
            )

        entries = tuple(
            build_roster_entry(candidate, query, thresholds) for candidate in ordered_candidates
        )
        total = len(entries)
        withdrawn_entries = tuple(entry for entry in entries if entry.withdrawn)
        retained_entries = tuple(entry for entry in entries if not entry.withdrawn)
        withdrawn_count = len(withdrawn_entries)
        scope = classify_deviation_scope(total, withdrawn_count, thresholds)
        ratio = withdrawn_count / total

        if scope == SCOPE_BATCH_WIDE:
            status = ROSTER_STATUS_BATCH_WIDE_HOLD
            reason = (
                f"BATCH_WIDE_HOLD: {withdrawn_count}/{total} candidates "
                f"({ratio:.0%}) breach hydrology tolerances; whole batch held without split dispatch"
            )
        elif scope == SCOPE_ISOLATED:
            status = ROSTER_STATUS_ISOLATED_REMOVAL
            reason = (
                f"ISOLATED_REMOVAL: {withdrawn_count}/{total} candidates breach hydrology tolerances; "
                "only the deviating lots are withdrawn, remaining lots continue to quota allocation"
            )
        else:
            status = ROSTER_STATUS_ACTIVE
            reason = "all recalled lots stay within the requested hydrology envelope"

        return CalibrationRoster(
            roster_id=roster_id,
            fingerprint=fingerprint,
            request_id=query.request_id,
            status=status,
            deviation_scope=scope,
            config_hash=config_hash,
            revision=revision,
            total_candidates=total,
            retained_count=len(retained_entries),
            withdrawn_count=withdrawn_count,
            deviation_ratio=ratio,
            entries=entries,
            retained_ids=tuple(entry.curtain_id for entry in retained_entries),
            withdrawn_ids=tuple(entry.curtain_id for entry in withdrawn_entries),
            thresholds=thresholds,
            reason=reason,
            signed_at_utc=timestamp,
        )
