from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import secrets
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from psycopg import connect, sql
from psycopg.conninfo import make_conninfo

import app as desk

DASH = {"X-Desk-Client": "dashboard"}
APPLICATION = {
    "company": "Example Company", "role": "Integration Engineer",
    "summary": "Submitted a tailored CV.", "arrangement": "remote",
    "salary_min": 1800, "salary_max": 2400, "currency": "USD", "pay_period": "month",
}


class DeskTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.token = secrets.token_urlsafe(32)
        test_dsn = os.environ.get("DESK_TEST_POSTGRES", "")
        if test_dsn:
            schema = "desk_test_" + secrets.token_hex(8)
            with connect(test_dsn) as connection:
                connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            self.addCleanup(self.remove_test_schema, test_dsn, schema)
            test_dsn = make_conninfo(test_dsn, options=f"-c search_path={schema}")
        self.enterContext(patch.multiple(desk, DEMO=False, OWNER_TOKEN=self.token,
                                         COOKIE_SECURE=False, DB_PATH=Path(folder) / "desk.sqlite",
                                         DATABASE_URL=test_dsn))
        self.client = self.enterContext(TestClient(desk.app))

    def remove_test_schema(self, dsn, schema):
        with connect(dsn) as connection:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

    def login(self):
        result = self.client.post("/api/session", json={"token":self.token}, headers=DASH)
        self.assertEqual(result.status_code, 200)
        self.assertIn("HttpOnly", result.headers["Set-Cookie"])

    def agent(self, name):
        result = self.client.post("/api/agents", json={"name":name}, headers=DASH)
        self.assertEqual(result.status_code, 201)
        return result.json(), {"Authorization":"Bearer " + result.json()["key"]}

    def report(self, headers):
        return self.client.put("/api/agent/applications/example-1", headers=headers, json=APPLICATION)

    def test_host_readiness_exposes_no_private_data(self):
        result = self.client.get("/health")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json(), {"status": "ok"})
        with TestClient(desk.app, base_url="https://desk.example") as client:
            with patch.object(desk, "COOKIE_SECURE", True):
                result = client.post("/api/session", json={"token": self.token}, headers=DASH)
                self.assertIn("Secure", result.headers["Set-Cookie"])
                self.assertEqual(client.get("/api/state").status_code, 200)

    def test_unconfigured_private_mode_blocks_owner_access(self):
        with patch.object(desk, "OWNER_TOKEN", ""):
            self.assertEqual(self.client.get("/api/state").status_code, 503)
            self.assertEqual(self.client.post("/api/session", json={"token":"test"}, headers=DASH).status_code, 503)

    def test_owner_data_requires_login_and_write_header(self):
        self.assertEqual(self.client.get("/api/state").status_code, 401)
        self.assertEqual(self.client.get("/api/export.csv").status_code, 401)
        self.login()
        self.assertEqual(self.client.post("/api/applications", json=APPLICATION).status_code, 403)
        self.assertEqual(self.client.get("/api/state").json()["applications"], [])

    def test_simultaneous_retries_create_one_application(self):
        self.login()
        _, key = self.agent("First agent")
        with ThreadPoolExecutor(max_workers=5) as pool:
            replies = list(pool.map(lambda _: self.report(key), range(5)))
        self.assertEqual([result.status_code for result in replies], [200] * 5)
        self.assertEqual(sum(not result.json()["replayed"] for result in replies), 1)
        self.assertEqual(len(self.client.get("/api/state").json()["events"]), 1)

    def test_agent_isolation_and_cross_agent_duplicate_detection(self):
        self.login()
        _, first = self.agent("First agent")
        _, second = self.agent("Second agent")
        self.assertEqual(self.report(first).status_code, 200)
        self.assertEqual(self.report(second).status_code, 409)
        self.assertEqual(self.client.get("/api/agent/applications", headers=second).json(), [])
        change = self.client.patch("/api/agent/applications/example-1", headers=second,
                                   json={"stage":"replied","request_id":"reply-1"})
        self.assertEqual(change.status_code, 404)

    def test_idempotent_outcome_and_calendar_with_timezone(self):
        self.login()
        _, key = self.agent("First agent")
        record = self.report(key).json()["application"]
        path = "/api/agent/applications/example-1"
        patch_body = {"stage":"interview","request_id":"schedule-1","expected_stage":"applied",
                      "interview_at":"2026-12-15T14:00:00+05:00","note":"Screen scheduled by employer."}
        for _ in range(2):
            result = self.client.patch(path, headers=key, json=patch_body)
            self.assertEqual(result.status_code, 200)
        self.assertEqual(len(self.client.get("/api/state").json()["events"]), 2)
        changed = self.client.patch(path, headers=key, json={**patch_body,"note":"Different body"})
        self.assertEqual(changed.status_code, 409)
        late_report = self.report(key).json()
        self.assertEqual(late_report["application"]["stage"], "interview")
        calendar = self.client.get(f"/api/applications/{record['id']}/interview.ics")
        self.assertIn("DTSTART:20261215T090000Z", calendar.text)
        self.assertIn("SUMMARY:Example Company interview", calendar.text)

    def test_key_rotation_and_revocation(self):
        self.login()
        agent, original = self.agent("First agent")
        base = f"/api/agents/{agent['id']}"
        rotated = self.client.post(base + "/rotate", headers=DASH).json()
        new = {"Authorization":"Bearer " + rotated["key"]}
        self.assertEqual(self.report(original).status_code, 401)
        self.assertEqual(self.report(new).status_code, 200)
        self.assertEqual(self.client.post(base + "/revoke", headers=DASH).status_code, 200)
        self.assertEqual(self.client.get("/api/agent/applications", headers=new).status_code, 401)

    def test_stale_edits_pay_validation_and_csv(self):
        self.login()
        new = self.client.post("/api/applications", headers=DASH, json=APPLICATION).json()
        path = f"/api/applications/{new['id']}"
        self.assertEqual(self.client.patch(path, headers=DASH, json={"salary_min":9999}).status_code, 422)
        self.assertEqual(self.client.patch(path, headers=DASH, json={"summary":"Revised."}).status_code, 200)
        self.assertEqual(self.client.patch(path, headers=DASH, json={
            "summary":"Stale text", "expected_updated_at":new["updated_at"],
        }).status_code, 409)
        export = self.client.get("/api/export.csv").text
        self.assertIn("USD,1800,2400,month", export)
        self.assertIn("Revised.", export)
