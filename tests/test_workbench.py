import copy
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from urllib.parse import quote

import httpx
from fastapi.testclient import TestClient

from app.core.common import WorkbenchError
from app.main import create_app
from app.repositories.SQLite.database import connect, initialize
from app.services import analysis, execution
from app.services.seed import SEED_PATH

MISSING = "P001|ChatGPT|2026-10-10"
VALID = "B001|Gemini|2026-10-10"
STALLED = "P003|Gemini|2026-10-10"
PREFIX = "/api/v1"
DAY = "2026-10-10"
BEFORE = "2026-10-12T09:00:00+08:00"
AFTER = "2026-10-12T12:01:00+08:00"


def task_url(key):
    return "/tasks/" + quote(key, safe="")


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        # 每个用例使用自己的空库。手动认领尝试，便于精确断言并发和终态。
        temp = self.enterContext(TemporaryDirectory())
        self.db_path = Path(temp) / "test.sqlite3"
        self.seed_path = Path(temp) / "seed.json"
        self.seed_data = json.loads(SEED_PATH.read_text(encoding="utf-8-sig"))
        self.write_seed(self.seed_data)
        self.client = self.enterContext(TestClient(
            create_app(self.db_path, self.seed_path, run_worker=False)
        ))

    def write_seed(self, payload):
        self.seed_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def get(self, endpoint, **kwargs):
        response = self.client.get(PREFIX + endpoint, **kwargs)
        response.raise_for_status()
        return response.json()

    def post(self, endpoint, payload=None):
        response = self.client.post(PREFIX + endpoint, json=payload)
        response.raise_for_status()
        return response.json()

    def seed(self):
        return self.post("/seed/load")["counts"]

    def scan(self, as_of=BEFORE):
        report = self.post("/audits", {"as_of": as_of, "date_from": DAY, "date_to": DAY})
        return self.get("/audits/" + report["audit_id"])

    def advance(self):
        job = execution.claim(self.db_path)
        self.assertIsNotNone(job)
        execution.execute(self.db_path, job)
        response = self.client.get(PREFIX + "/attempts/" + job["attempt_id"])
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_idempotent_import_and_migration(self):
        expected = {
            "connectors": 3, "assets": 12, "intents": 12, "expected_tasks": 144, "task_attempts": 140,
            "collection_records": 123, "analysis_results": 106, "metric_snapshots": 36, "recovery_fixtures": 43,
        }
        self.assertEqual({key: value["inserted"] for key, value in self.seed().items()}, expected)
        initialize(self.db_path)
        self.assertEqual({key: value["existing"] for key, value in self.seed().items()}, expected)
        with connect(self.db_path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0], 1)
            for table in expected:
                self.assertEqual(list(db.execute(f"PRAGMA foreign_key_list({table})")), [])
        self.assertEqual(self.get("/overview")["valid_completed"], 100)

    def test_invalid_seed_atomic_and_conflict_rollback(self):
        broken = copy.deepcopy(self.seed_data)
        broken["expected_tasks"][0]["asset_id"] = "ABSENT"
        self.write_seed(broken)
        response = self.client.post(PREFIX + "/seed/load")
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (422, "INVALID_INPUT"))
        with connect(self.db_path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM assets").fetchone()[0], 0)

        self.write_seed(self.seed_data)
        self.seed()
        changed = copy.deepcopy(self.seed_data)
        connector = {**changed["connectors"][0], "connector_id": "NEW", "platform": "New"}
        changed["connectors"].insert(0, connector)
        changed["assets"][0]["asset_name"] = "Conflict"
        self.write_seed(changed)
        response = self.client.post(PREFIX + "/seed/load")
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "SEED_CONFLICT"))
        with connect(self.db_path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM connectors").fetchone()[0], 3)

    def test_filters_and_source_chain(self):
        self.seed()
        filters = {"brand_id": "B001", "platform": "Gemini", "date_from": DAY, "date_to": DAY}
        summary = self.get("/overview", params=filters)
        self.assertEqual((summary["expected_tasks"], summary["valid_completed"], summary["mention_rate"]), (4, 2, .5))
        self.assertEqual(len(self.get("/tasks", params=filters)["items"]), 4)
        self.assertEqual(len(self.get("/tasks", params={**filters, "asset_id": "P002"})["items"]), 1)
        self.assertIsNone(self.get("/overview", params={"asset_id": "unknown"})["completion_rate"])
        detail = self.get(task_url(VALID))
        output = detail["current_result"]["output"]
        self.assertIn(output["evidence_text"], detail["result_capture"]["raw_answer"])
        self.assertTrue(all(url == detail["result_capture"]["source_url"] for url in output["citation_urls"]))

    def test_model_timeout_and_invalid_evidence_keep_prior_version(self):
        self.seed()
        incumbent = self.get(task_url(VALID))["current_result"]["result_id"]
        with patch("app.services.analysis.parse", side_effect=WorkbenchError("MODEL_TIMEOUT", "超时")):
            self.post(task_url(VALID) + "/reanalyze", {})
            self.assertEqual(self.advance()["error"]["code"], "MODEL_TIMEOUT")
        output = {
            "summary": "bad", "brand_mentioned": True, "recommended": False, "evidence_text": "not-in-source",
            "citation_urls": [], "risk_flags": [],
        }
        with patch("app.services.analysis.parse", return_value=(output, "test")):
            self.post(task_url(VALID) + "/reanalyze", {})
            result = self.advance()
        self.assertEqual((result["state"], result["stage"], result["error"]["code"]),
                         ("failed", "validation", "EVIDENCE_MISMATCH"))
        self.assertEqual(self.get(task_url(VALID))["current_result"]["result_id"], incumbent)

    def test_compatible_live_request_maps_response(self):
        self.seed()
        detail = self.get(task_url(VALID))
        capture = detail["capture"]
        expected = analysis.mock_parse(capture["raw_answer"], capture["source_url"], detail["task"])
        payload = {"choices": [{"message": {"content": json.dumps(expected)}}]}
        # 代替网络调用，直接验证兼容协议的数据映射，无需真实模型密钥。
        response = httpx.Response(200, json=payload, request=httpx.Request("POST", "https://model.example/v1/chat/completions"))
        with (
            patch.dict("os.environ", {"LLM_MODE": "live", "LLM_BASE_URL": "https://model.example/v1",
                                      "LLM_MODEL": "test-model", "LLM_API_KEY": "mock-token"}),
            patch("app.services.analysis.httpx.post", return_value=response) as sender,
        ):
            self.post(task_url(VALID) + "/reanalyze", {})
            self.assertEqual(self.advance()["state"], "completed")
        sender.assert_called_once()
        self.assertEqual(sender.call_args.args[0], "https://model.example/v1/chat/completions")
        new = self.get(task_url(VALID))["current_result"]
        self.assertEqual((new["model_mode"], new["model_name"], new["output"]), ("live", "test-model", expected))

    def test_audit_snapshot_and_current_recovery(self):
        self.seed()
        report = self.scan()
        self.assertTrue({"missing_task", "collection_failed", "analysis_failed", "queued_stale", "running_stale",
                         "duplicate_attempt", "completed_without_result", "invalid_evidence",
                         "aggregate_inconsistency"} <= set(report["summary"]))
        self.assertNotIn("delivery_late", report["summary"])
        self.assertIn("delivery_late", self.scan(AFTER)["summary"])
        snapshot = next(f for f in report["findings"] if f["category"] == "aggregate_inconsistency"
                        and f["evidence"]["brand_id"] == "B001" and f["evidence"]["platform"] == "Gemini")
        self.assertEqual(snapshot["evidence"]["computed"], {"expected_tasks": 4, "valid_completed": 2, "mention_rate": .5})
        finding = next(f for f in report["findings"] if f["category"] == "running_stale" and f["task_key"] == STALLED)
        self.post(task_url(STALLED) + "/recover", {"finding_id": finding["finding_id"]})
        self.assertEqual(self.advance()["state"], "completed")
        self.assertEqual(self.get("/overview")["valid_completed"], 101)
        replay = next(f for f in self.scan()["findings"] if f["category"] == "aggregate_inconsistency"
                      and f["evidence"] == snapshot["evidence"])
        self.assertEqual(replay["resolution"]["status"], "review_only")

    def test_concurrent_recovery_preserves_old_finding(self):
        self.seed()
        report = self.scan()
        finding = next(f for f in report["findings"] if f["category"] == "missing_task" and f["task_key"] == MISSING)
        endpoint, payload = task_url(MISSING) + "/recover", {"finding_id": finding["finding_id"]}
        # 在执行器认领前并发提交，核对所有响应是否指向同一活动尝试。
        with ThreadPoolExecutor(max_workers=4) as workers:
            replies = list(workers.map(lambda _: self.post(endpoint, payload), range(4)))
        self.assertEqual(len({reply["attempt_id"] for reply in replies}), 1)
        self.assertEqual(sum(reply["status"] == "queued" for reply in replies), 1)
        completed = self.advance()
        self.assertEqual(completed["state"], "completed")
        resolved = self.post(endpoint, payload)
        self.assertEqual(resolved["status"], "already_resolved")
        with patch("app.services.analysis.parse", side_effect=WorkbenchError("MODEL_TIMEOUT", "超时")):
            self.post(task_url(MISSING) + "/reanalyze", {})
            self.advance()
        self.assertEqual(self.post(endpoint, payload)["attempt_id"], completed["attempt_id"])
        self.seed()
        self.assertEqual(self.get("/overview")["valid_completed"], 101)
        self.assertEqual(len(self.get(task_url(MISSING))["attempts"]), 2)

    def test_request_rejections_do_not_enqueue(self):
        self.seed()
        report = self.scan()
        review_only = next(f for f in report["findings"] if f["category"] == "duplicate_attempt")
        response = self.client.post(PREFIX + task_url(review_only["task_key"]) + "/recover", json={
            "finding_id": review_only["finding_id"],
        })
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "FINDING_REVIEW_ONLY"))
        response = self.client.post(PREFIX + task_url(MISSING) + "/reanalyze", json={})
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "RECOVERY_INPUT_UNAVAILABLE"))
        self.assertEqual(self.get(task_url(MISSING))["attempts"], [])

    def test_restart_drains_queue_and_keeps_seed_history(self):
        self.seed()
        running = self.post(task_url(VALID) + "/reanalyze", {})
        execution.claim(self.db_path)
        queued = self.post(task_url(STALLED) + "/reanalyze", {})
        with TestClient(create_app(self.db_path)) as restarted:
            for _ in range(45):
                latest = restarted.get(PREFIX + "/attempts/" + queued["attempt_id"]).json()
                if latest["state"] not in {"queued", "running"}:
                    break
                time.sleep(.1)
            self.assertEqual(latest["state"], "completed")
        self.assertEqual(self.get("/attempts/" + running["attempt_id"])["error"]["code"], "WORKER_INTERRUPTED")
        self.assertEqual(sum(row["state"] == "running" for row in self.get(task_url(STALLED))["attempts"]), 2)
