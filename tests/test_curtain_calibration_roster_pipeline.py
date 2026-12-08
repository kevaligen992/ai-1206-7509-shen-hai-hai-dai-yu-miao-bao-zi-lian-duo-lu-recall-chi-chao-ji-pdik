"""End-to-end tests for pre-quota calibration roster behavior inside KelpSporePipeline and HTTP routes."""

import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from kelp_spore_recall.pipeline import KelpSporePipeline
from kelp_spore_recall.redtide_rule_hub import RulePublishRequest, RuleRollbackRequest
from kelp_spore_recall.server import KelpHttpServer

SGW_PAYLOAD = {
    "request_id": "ROSTER-E2E-1",
    "sea_area": "荣成桑沟湾",
    "cultivar": "HJ-901",
    "sst_c": 11.4,
    "salinity_psu": 31.3,
    "raft_depth_m": 5.0,
    "requested_quota": 37,
    "observed_at": "2026-12-01T10:00:00+08:00",
    "keywords": ["deep-raft", "high-yield"],
}


class TestPipelineCalibrationRoster(unittest.TestCase):
    def test_dispatch_response_carries_roster_before_quota(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pipe = KelpSporePipeline(db_path=Path(tmp) / "roster.sqlite")
            try:
                res = pipe.dispatch_request(dict(SGW_PAYLOAD))
                roster = res["calibration_roster"]
                self.assertIn(roster["status"], {"ACTIVE", "ISOLATED_REMOVAL"})
                self.assertTrue(roster["roster_id"].startswith("RSTR-"))
                self.assertEqual(roster["config_hash"], res["config_hash"])
                self.assertEqual(roster["revision"], res["revision"])
                # Entries are unique and cover every quarantine-allowed candidate.
                entry_ids = [entry["curtain_id"] for entry in roster["entries"]]
                self.assertEqual(len(entry_ids), len(set(entry_ids)))
                self.assertEqual(set(entry_ids), set(res["quarantine"]["allowed_ids"]))
                # Quota lines never reference a withdrawn lot.
                withdrawn = set(roster["withdrawn_ids"])
                quota_ids = {
                    line["curtain_id"]
                    for line in res["quota_plan"]["lines"]
                    if line["allocated_curtains"] > 0
                }
                self.assertTrue(quota_ids.isdisjoint(withdrawn))
                self.assertEqual(res["ledger_entry"]["body"]["roster_id"], roster["roster_id"])
                self.assertTrue(pipe.dispatch_log.verify_chain().valid)
            finally:
                pipe.close()

    def test_retry_returns_same_roster_without_duplicate_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pipe = KelpSporePipeline(db_path=Path(tmp) / "retry.sqlite")
            try:
                first = pipe.dispatch_request(dict(SGW_PAYLOAD))
                retry = pipe.dispatch_request(dict(SGW_PAYLOAD, request_id="ROSTER-E2E-RETRY"))
                self.assertEqual(
                    first["calibration_roster"]["roster_id"],
                    retry["calibration_roster"]["roster_id"],
                )
                self.assertTrue(retry["calibration_roster"]["cache_hit"])
                self.assertEqual(
                    [e["curtain_id"] for e in first["calibration_roster"]["entries"]],
                    [e["curtain_id"] for e in retry["calibration_roster"]["entries"]],
                )
                self.assertEqual(pipe.roster_service.cache_stats()["registry_entries"], 1)
            finally:
                pipe.close()

    def test_batch_wide_deviation_holds_full_batch_without_split_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pipe = KelpSporePipeline(db_path=Path(tmp) / "hold.sqlite")
            try:
                tight_policy = dict(pipe.rule_hub.active_policy()["payload"])
                tight_policy["hydrology_sst_tolerance_c"] = 0.5
                tight_policy["policy_id"] = "kelp-policy-tight-hydrology"
                pipe.rule_hub.publish(RulePublishRequest(expected_revision=1, policy_payload=tight_policy))

                res = pipe.dispatch_request(dict(SGW_PAYLOAD, request_id="ROSTER-E2E-HOLD"))
                self.assertEqual(res["verdict"], "BATCH_WIDE_HOLD")
                self.assertEqual(res["calibration_roster"]["deviation_scope"], "BATCH_WIDE")
                self.assertEqual(res["quota_plan"]["allocated_total"], 0)
                self.assertEqual(res["quota_plan"]["unfulfilled_shortfall"], SGW_PAYLOAD["requested_quota"])
                self.assertEqual(res["quota_plan"]["lines"], [])
                self.assertIn("BATCH_WIDE_HOLD", res["calibration_roster"]["reason"])
                self.assertEqual(res["ledger_entry"]["verdict"], "BATCH_WIDE_HOLD")
            finally:
                pipe.close()

    def test_publish_then_rollback_isolates_old_rosters_and_resigns_new_requests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pipe = KelpSporePipeline(db_path=Path(tmp) / "isolation.sqlite")
            try:
                v1 = pipe.dispatch_request(dict(SGW_PAYLOAD))
                v1_roster_id = v1["calibration_roster"]["roster_id"]
                v1_hash = v1["config_hash"]

                tight_policy = dict(pipe.rule_hub.active_policy()["payload"])
                tight_policy["hydrology_sst_tolerance_c"] = 0.5
                tight_policy["policy_id"] = "kelp-policy-tight-hydrology"
                pipe.rule_hub.publish(RulePublishRequest(expected_revision=1, policy_payload=tight_policy))
                self.assertEqual(
                    pipe.roster_service.get_roster(v1_roster_id).status,
                    "INVALIDATED_VERSION",
                )

                v2 = pipe.dispatch_request(dict(SGW_PAYLOAD, request_id="ROSTER-E2E-V2"))
                self.assertNotEqual(v2["calibration_roster"]["roster_id"], v1_roster_id)

                rollback = pipe.rule_hub.rollback(
                    RuleRollbackRequest(expected_revision=2, target_revision=1)
                )
                self.assertEqual(rollback.active_config_hash, v1_hash)
                v3 = pipe.dispatch_request(dict(SGW_PAYLOAD, request_id="ROSTER-E2E-V3"))
                # Post-rollback requests use the restored version but never reuse stale rosters.
                self.assertNotIn(
                    v3["calibration_roster"]["roster_id"],
                    {v1_roster_id, v2["calibration_roster"]["roster_id"]},
                )
                self.assertEqual(v3["verdict"], "DISPATCH_APPROVED")
                invalidated = pipe.list_calibration_rosters(status="INVALIDATED_VERSION")["rosters"]
                self.assertEqual(len(invalidated), 2)
            finally:
                pipe.close()

    def test_roster_endpoint_lists_isolated_and_active_rosters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pipe = KelpSporePipeline(db_path=Path(tmp) / "http_roster.sqlite")
            srv = KelpHttpServer(("127.0.0.1", 0), pipeline=pipe, export_dir=Path(tmp) / "exports")
            port = srv.server_address[1]
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                pipe.dispatch_request(dict(SGW_PAYLOAD))
                tight_policy = dict(pipe.rule_hub.active_policy()["payload"])
                tight_policy["hydrology_sst_tolerance_c"] = 0.5
                tight_policy["policy_id"] = "kelp-policy-tight-hydrology"
                pipe.rule_hub.publish(RulePublishRequest(expected_revision=1, policy_payload=tight_policy))
                pipe.dispatch_request(dict(SGW_PAYLOAD, request_id="ROSTER-HTTP-V2"))

                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/roster/entries", timeout=3
                ) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(resp.status, 200)
                rosters = body["data"]["rosters"]
                self.assertEqual(len(rosters), 2)
                statuses = {roster["status"] for roster in rosters}
                self.assertIn("INVALIDATED_VERSION", statuses)

                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/roster/entries?status=INVALIDATED_VERSION",
                    timeout=3,
                ) as resp:
                    filtered = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(len(filtered["data"]["rosters"]), 1)
                self.assertEqual(filtered["data"]["rosters"][0]["status"], "INVALIDATED_VERSION")
            finally:
                srv.shutdown()
                srv.server_close()
                pipe.close()
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
