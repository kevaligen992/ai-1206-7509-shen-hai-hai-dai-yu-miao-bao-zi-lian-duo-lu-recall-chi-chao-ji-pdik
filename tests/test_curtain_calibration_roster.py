"""Unit tests for curtain_calibration_roster hydrology scoping, version isolation, and idempotent checkout."""

import threading
import unittest

from kelp_spore_recall.curtain_calibration_roster import (
    ROSTER_STATUS_ACTIVE,
    ROSTER_STATUS_BATCH_WIDE_HOLD,
    ROSTER_STATUS_EMPTY,
    ROSTER_STATUS_INVALIDATED,
    ROSTER_STATUS_ISOLATED_REMOVAL,
    SCOPE_BATCH_WIDE,
    SCOPE_ISOLATED,
    SCOPE_NONE,
    CurtainCalibrationRosterService,
    HydrologyThresholds,
    classify_deviation_scope,
    compute_batch_fingerprint,
)
from kelp_spore_recall.kelp_multi_recall.contracts import (
    ChannelScoreBreakdown,
    MultiRecallCandidate,
    SporeCurtainLot,
)
from kelp_spore_recall.spore_query_intake.contracts import NormalizedSporeQuery

ZERO_BREAKDOWN = ChannelScoreBreakdown(0.0, 0.0, 0.0, 1, 1, 1, 0.5, 0.5, 0.5, 0.05, 0.5)


def make_query(sst_c: float = 11.0, salinity_psu: float = 31.5, raft_depth_m: float = 5.0) -> NormalizedSporeQuery:
    return NormalizedSporeQuery(
        request_id="ROSTER-UT-REQ",
        sea_area_code="SGW",
        cultivar_code="HJ-901",
        sst_c=sst_c,
        salinity_psu=salinity_psu,
        raft_depth_m=raft_depth_m,
        requested_quota=20,
        observed_at_utc="2026-12-01T00:00:00Z",
        keywords=("deep-raft",),
    )


def make_candidate(
    curtain_id: str,
    sst_c: float,
    ideal_salinity_psu: float = 31.5,
    raft_depth_m: float = 5.0,
) -> MultiRecallCandidate:
    lot = SporeCurtainLot(
        curtain_id=curtain_id,
        nursery_id=f"NUR-{curtain_id}",
        sea_area="SGW",
        cultivar="HJ-901",
        substrate="polyamide_twine",
        raft_depth_m=raft_depth_m,
        ideal_sst_c=11.0,
        ideal_salinity_psu=ideal_salinity_psu,
        spore_density_per_cm2=45.0,
        historical_survival_rate=0.9,
        exposure_propensity=0.5,
        exposure_position=2,
        available_curtains=20,
        sst_c=sst_c,
        pst_ug_100g=10.0,
        algal_cells_per_l=2000,
    )
    return MultiRecallCandidate(lot=lot, fused_score=0.7, breakdown=ZERO_BREAKDOWN)


class TestDeviationClassification(unittest.TestCase):
    def setUp(self) -> None:
        self.thresholds = HydrologyThresholds()

    def test_scope_none_when_no_withdrawal(self) -> None:
        self.assertEqual(classify_deviation_scope(4, 0, self.thresholds), SCOPE_NONE)
        self.assertEqual(classify_deviation_scope(0, 0, self.thresholds), SCOPE_NONE)

    def test_scope_isolated_below_ratio(self) -> None:
        # 1/4 = 0.25 below the 0.5 batch-wide ratio.
        self.assertEqual(classify_deviation_scope(4, 1, self.thresholds), SCOPE_ISOLATED)

    def test_scope_batch_wide_at_and_above_ratio(self) -> None:
        # 2/4 = 0.5 hits the configured ratio threshold.
        self.assertEqual(classify_deviation_scope(4, 2, self.thresholds), SCOPE_BATCH_WIDE)
        self.assertEqual(classify_deviation_scope(4, 4, self.thresholds), SCOPE_BATCH_WIDE)
        tight = HydrologyThresholds(batch_wide_deviation_ratio=0.8)
        self.assertEqual(classify_deviation_scope(4, 2, tight), SCOPE_ISOLATED)
        self.assertEqual(classify_deviation_scope(4, 4, tight), SCOPE_BATCH_WIDE)


class TestRosterCheckout(unittest.TestCase):
    def setUp(self) -> None:
        self.service = CurtainCalibrationRosterService(active_config_hash="cfg-v1")
        self.thresholds = HydrologyThresholds()

    def test_all_within_envelope_returns_active_roster(self) -> None:
        query = make_query()
        candidates = [
            make_candidate("LOT-A", sst_c=11.5),
            make_candidate("LOT-B", sst_c=10.8, ideal_salinity_psu=31.0, raft_depth_m=5.5),
        ]
        roster = self.service.checkout_roster(query, candidates, "cfg-v1", 1, self.thresholds)
        self.assertEqual(roster.status, ROSTER_STATUS_ACTIVE)
        self.assertEqual(roster.deviation_scope, SCOPE_NONE)
        self.assertEqual(roster.withdrawn_count, 0)
        self.assertEqual(roster.retained_count, 2)
        self.assertTrue(all(not entry.withdrawn for entry in roster.entries))
        self.assertEqual(roster.config_hash, "cfg-v1")
        self.assertEqual(roster.revision, 1)

    def test_isolated_deviation_only_withdraws_offending_lot(self) -> None:
        query = make_query(sst_c=11.0)
        candidates = [
            make_candidate("LOT-OK-1", sst_c=11.2),
            make_candidate("LOT-OK-2", sst_c=10.9),
            make_candidate("LOT-OK-3", sst_c=11.4),
            make_candidate("LOT-BAD", sst_c=15.5),  # gap 4.5 > 2.0 tolerance
        ]
        roster = self.service.checkout_roster(query, candidates, "cfg-v1", 1, self.thresholds)
        self.assertEqual(roster.status, ROSTER_STATUS_ISOLATED_REMOVAL)
        self.assertEqual(roster.deviation_scope, SCOPE_ISOLATED)
        self.assertEqual(roster.withdrawn_ids, ("LOT-BAD",))
        self.assertEqual(roster.retained_ids, ("LOT-OK-1", "LOT-OK-2", "LOT-OK-3"))
        bad_entry = next(entry for entry in roster.entries if entry.curtain_id == "LOT-BAD")
        self.assertTrue(bad_entry.withdrawn)
        self.assertTrue(any("SST_GAP" in reason for reason in bad_entry.deviation_reasons))
        self.assertIn("ISOLATED_REMOVAL", roster.reason)

    def test_salinity_and_depth_gaps_are_reported_independently(self) -> None:
        query = make_query(salinity_psu=31.5, raft_depth_m=5.0)
        candidates = [
            make_candidate("LOT-SAL", sst_c=11.0, ideal_salinity_psu=34.0, raft_depth_m=5.0),
            make_candidate("LOT-DEPTH", sst_c=11.0, ideal_salinity_psu=31.5, raft_depth_m=9.0),
        ]
        roster = self.service.checkout_roster(query, candidates, "cfg-v1", 1, self.thresholds)
        # Both withdrawn -> 2/2 batch-wide hold, but reasons must still be individually attributable.
        self.assertEqual(roster.status, ROSTER_STATUS_BATCH_WIDE_HOLD)
        sal_entry = next(entry for entry in roster.entries if entry.curtain_id == "LOT-SAL")
        depth_entry = next(entry for entry in roster.entries if entry.curtain_id == "LOT-DEPTH")
        self.assertTrue(any("SALINITY_GAP" in reason for reason in sal_entry.deviation_reasons))
        self.assertTrue(any("DEPTH_GAP" in reason for reason in depth_entry.deviation_reasons))

    def test_batch_wide_hold_blocks_full_batch_with_reason(self) -> None:
        query = make_query(sst_c=11.0)
        candidates = [
            make_candidate("LOT-A", sst_c=14.0),
            make_candidate("LOT-B", sst_c=14.5),
            make_candidate("LOT-C", sst_c=11.2),
            make_candidate("LOT-D", sst_c=11.3),
        ]
        roster = self.service.checkout_roster(query, candidates, "cfg-v1", 1, self.thresholds)
        self.assertEqual(roster.status, ROSTER_STATUS_BATCH_WIDE_HOLD)
        self.assertEqual(roster.deviation_scope, SCOPE_BATCH_WIDE)
        # Two lots remain within envelope but the whole batch is held; none of them may be dispatched.
        self.assertEqual(roster.retained_count, 2)
        self.assertEqual(roster.withdrawn_count, 2)
        self.assertEqual(roster.total_candidates, 4)
        self.assertEqual(roster.deviation_ratio, 0.5)
        self.assertIn("BATCH_WIDE_HOLD", roster.reason)
        self.assertIn("whole batch held", roster.reason)

    def test_empty_candidate_set_returns_empty_roster(self) -> None:
        roster = self.service.checkout_roster(make_query(), (), "cfg-v1", 1, self.thresholds)
        self.assertEqual(roster.status, ROSTER_STATUS_EMPTY)
        self.assertEqual(roster.total_candidates, 0)
        self.assertEqual(roster.entries, ())

    def test_duplicate_curtain_ids_collapse_to_single_entry(self) -> None:
        query = make_query()
        candidate = make_candidate("LOT-DUP", sst_c=11.2)
        roster = self.service.checkout_roster(
            query, [candidate, candidate, candidate], "cfg-v1", 1, self.thresholds
        )
        self.assertEqual(roster.total_candidates, 1)
        self.assertEqual(len(roster.entries), 1)
        self.assertEqual([entry.curtain_id for entry in roster.entries], ["LOT-DUP"])


class TestRosterIdempotency(unittest.TestCase):
    def setUp(self) -> None:
        self.service = CurtainCalibrationRosterService(active_config_hash="cfg-v1")
        self.thresholds = HydrologyThresholds()
        self.candidates = [
            make_candidate("LOT-A", sst_c=11.2),
            make_candidate("LOT-B", sst_c=11.4),
        ]

    def test_retry_with_different_request_id_resolves_to_same_roster(self) -> None:
        first_query = make_query()
        second_query = NormalizedSporeQuery(**{**first_query.__dict__, "request_id": "RETRY-REQ-ID"})
        first = self.service.checkout_roster(first_query, self.candidates, "cfg-v1", 1, self.thresholds)
        second = self.service.checkout_roster(second_query, self.candidates, "cfg-v1", 1, self.thresholds)
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)
        self.assertEqual(first.roster_id, second.roster_id)
        self.assertEqual(first.fingerprint, second.fingerprint)
        self.assertEqual(self.service.cache_stats()["misses"], 1)
        self.assertEqual(self.service.cache_stats()["hits"], 1)

    def test_different_parameters_produce_distinct_fingerprints(self) -> None:
        base_query = make_query()
        warm_query = NormalizedSporeQuery(**{**base_query.__dict__, "sst_c": 13.0})
        fp_base = compute_batch_fingerprint(base_query, self.candidates, self.thresholds, "cfg-v1")
        fp_warm = compute_batch_fingerprint(warm_query, self.candidates, self.thresholds, "cfg-v1")
        self.assertNotEqual(fp_base, fp_warm)
        first = self.service.checkout_roster(base_query, self.candidates, "cfg-v1", 1, self.thresholds)
        second = self.service.checkout_roster(warm_query, self.candidates, "cfg-v1", 1, self.thresholds)
        self.assertNotEqual(first.roster_id, second.roster_id)

    def test_concurrent_checkout_creates_exactly_one_roster(self) -> None:
        query = make_query()
        outcomes: list[str] = []
        barrier = threading.Barrier(16)
        lock = threading.Lock()

        def worker() -> None:
            barrier.wait()
            roster = self.service.checkout_roster(query, self.candidates, "cfg-v1", 1, self.thresholds)
            with lock:
                outcomes.append(roster.roster_id)

        threads = [threading.Thread(target=worker) for _ in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(outcomes), 16)
        self.assertEqual(len(set(outcomes)), 1)
        self.assertEqual(self.service.cache_stats()["registry_entries"], 1)
        self.assertEqual(self.service.cache_stats()["active_fingerprints"], 1)


class TestRosterVersionIsolation(unittest.TestCase):
    def setUp(self) -> None:
        self.service = CurtainCalibrationRosterService(active_config_hash="cfg-v1")
        self.thresholds = HydrologyThresholds()
        self.candidates = [make_candidate("LOT-A", sst_c=11.2)]
        self.query = make_query()

    def test_publish_invalidates_existing_roster_and_clears_fingerprint_index(self) -> None:
        roster = self.service.checkout_roster(self.query, self.candidates, "cfg-v1", 1, self.thresholds)
        isolated = self.service.invalidate_cache("cfg-v2")
        self.assertEqual(isolated, 1)
        stale = self.service.get_roster(roster.roster_id)
        self.assertEqual(stale.status, ROSTER_STATUS_INVALIDATED)
        self.assertEqual(self.service.active_config_hash, "cfg-v2")
        self.assertEqual(self.service.cache_stats()["active_fingerprints"], 0)
        # The invalidated roster is retained for audit rather than deleted.
        self.assertEqual(len(self.service.list_rosters()), 1)

    def test_new_request_after_invalidation_signs_fresh_roster(self) -> None:
        old = self.service.checkout_roster(self.query, self.candidates, "cfg-v1", 1, self.thresholds)
        self.service.invalidate_cache("cfg-v2")
        new = self.service.checkout_roster(self.query, self.candidates, "cfg-v2", 2, self.thresholds)
        self.assertNotEqual(old.roster_id, new.roster_id)
        self.assertFalse(new.cache_hit)
        self.assertEqual(new.config_hash, "cfg-v2")
        self.assertEqual(new.revision, 2)
        self.assertEqual(self.service.get_roster(old.roster_id).status, ROSTER_STATUS_INVALIDATED)
        self.assertEqual(self.service.get_roster(new.roster_id).status, ROSTER_STATUS_ACTIVE)

    def test_rollback_reuses_neither_old_nor_intermediate_roster(self) -> None:
        v1 = self.service.checkout_roster(self.query, self.candidates, "hash-v1", 1, self.thresholds)
        self.service.invalidate_cache("hash-v2")
        v2 = self.service.checkout_roster(self.query, self.candidates, "hash-v2", 2, self.thresholds)
        self.service.invalidate_cache("hash-v1")  # rollback restores v1 content under a new revision pointer
        v3 = self.service.checkout_roster(self.query, self.candidates, "hash-v1", 3, self.thresholds)
        self.assertNotEqual(v3.roster_id, v1.roster_id)
        self.assertNotEqual(v3.roster_id, v2.roster_id)
        self.assertEqual(self.service.get_roster(v1.roster_id).status, ROSTER_STATUS_INVALIDATED)
        self.assertEqual(self.service.get_roster(v2.roster_id).status, ROSTER_STATUS_INVALIDATED)
        self.assertEqual(v3.status, ROSTER_STATUS_ACTIVE)

    def test_list_rosters_filters_by_status_and_config_hash(self) -> None:
        v1 = self.service.checkout_roster(self.query, self.candidates, "hash-v1", 1, self.thresholds)
        self.service.invalidate_cache("hash-v2")
        self.service.checkout_roster(self.query, self.candidates, "hash-v2", 2, self.thresholds)
        invalidated = self.service.list_rosters(status=ROSTER_STATUS_INVALIDATED)
        self.assertEqual([roster.roster_id for roster in invalidated], [v1.roster_id])
        v2_active = self.service.list_rosters(config_hash="hash-v2")
        self.assertEqual(len(v2_active), 1)
        self.assertEqual(v2_active[0].config_hash, "hash-v2")


if __name__ == "__main__":
    unittest.main()
