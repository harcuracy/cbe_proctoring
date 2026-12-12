"""Scoped integration credentials: route coverage, isolation and lifecycle boundaries."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
import uuid
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from starlette.websockets import WebSocketDisconnect

from test_helpers import ServiceCase
from app.core.access_control import authorize, digest
from app.core.api_permissions import PERMISSIONS, ROUTES
from app.core.database import SessionLocal
from app.models.data_models import AuditRecord, ManagedApiKey
from app.api.live_api import credentials
from app.core.live_connections import ConnectionManager
from app.main import app


class ManagedApiKeyTests(ServiceCase):
    def key(self, permissions, expires=None, headers=None):
        body = {"name": "Test integration " + uuid.uuid4().hex, "permissions": permissions}
        if expires:
            body["expires_at"] = expires
        result = self.client.post("/api-keys", headers=headers or self.admin, json=body)
        self.assertEqual(result.status_code, 201, result.text)
        self.assertEqual(result.headers["cache-control"], "no-store")
        value = result.json()
        return value, {"X-API-Key": value["api_key"]}

    def catalog(self):
        course_id = "keys-" + uuid.uuid4().hex
        path = f"/knowledge/courses/{course_id}/curriculum"
        result = self.client.put(path, headers=self.admin, json={"expected_version": 0, "course_title": "Python",
            "modules": [{"module_id": "basics", "title": "Basics", "lessons": [{"lesson_id": "lists", "title": "Lists"}]}]})
        self.assertEqual(result.status_code, 200, result.text)
        return path

    def test_secret_once_hashed_storage_metadata_listing_and_audit(self):
        issued, auth = self.key(["results:read"])
        self.assertTrue(issued["api_key"].startswith("f9k_" + issued["key"]["key_id"] + "_"))
        listing = self.client.get("/api-keys", headers=self.admin)
        self.assertEqual(listing.status_code, 200)
        self.assertNotIn(issued["api_key"], listing.text)
        self.assertNotIn("secret_hash", listing.text)
        self.assertEqual(self.client.get("/api-keys", headers=auth).status_code, 403)
        with SessionLocal() as db:
            row = db.get(ManagedApiKey, issued["key"]["key_id"])
            self.assertEqual(row.secret_hash, digest(issued["api_key"]))
            logs = db.query(AuditRecord).filter_by(action="api_key_created").all()
            self.assertTrue(any(row.id in log.details_json for log in logs))
            self.assertNotIn(issued["api_key"], repr([log.details_json for log in logs]))

    def test_permission_catalog_identifies_caller_grants_without_exposing_credentials(self):
        operator = self.client.get("/api-keys/permissions", headers=self.admin).json()["caller"]
        self.assertEqual(operator, {"key_id": None, "permissions": ["*"], "expires_at": None})
        expiry = (datetime.utcnow() + timedelta(days=2)).isoformat() + "Z"
        issued, auth = self.key(["keys:manage", "results:read"], expires=expiry)
        response = self.client.get("/api-keys/permissions", headers=auth)
        self.assertEqual(response.status_code, 200)
        caller = response.json()["caller"]
        self.assertEqual(caller["key_id"], issued["key"]["key_id"])
        self.assertEqual(caller["permissions"], ["keys:manage", "results:read"])
        self.assertEqual(caller["expires_at"], issued["key"]["expires_at"])
        self.assertNotIn(issued["api_key"], response.text)

    def test_permission_context_sync_async_and_concurrent_requests_are_isolated(self):
        path = self.catalog()
        _, reader = self.key(["curriculum:read"])
        _, writer = self.key(["curriculum:write"])
        _, reporter = self.key(["results:read"])
        self.assertEqual(self.client.get(path, headers=reader).status_code, 200)
        self.assertEqual(self.client.put(path, headers=reader, json={"expected_version": 1, "course_title": "Python",
            "modules": [{"module_id": "basics", "title": "Basics", "lessons": [{"lesson_id": "lists", "title": "Lists"}]}]}).status_code, 403)
        self.assertEqual(self.client.get("/metrics", headers=reporter).status_code, 403)
        self.assertEqual(self.client.post("/exams/generate", headers=reporter, json={
            "candidate_id": "synthetic", "completed_courses": [{"course_id": "python", "title": "Python",
            "content": "Lists are ordered mutable collections in Python. Indexes start at zero."}]}).status_code, 403)
        from test_exam_generation import CONFIG, REQUEST, RESULT
        _, generator = self.key(["exams:generate"])
        with patch("app.api.exam_api.settings", return_value=CONFIG), patch("app.services.exam_generation.complete_json",
                new=AsyncMock(return_value=json.dumps(RESULT))):
            generated = self.client.post("/exams/generate", headers=generator, json=REQUEST)
        self.assertEqual(generated.status_code, 200, generated.text)
        requests = [(reader, 200), (writer, 403)] * 10
        with ThreadPoolExecutor(max_workers=4) as pool:
            observed = list(pool.map(lambda item: (self.client.get(path, headers=item[0]).status_code, item[1]), requests))
        self.assertTrue(all(actual == expected for actual, expected in observed))

    def test_every_api_key_operation_and_metrics_has_a_documented_permission(self):
        spec = app.openapi()
        for path, methods in spec["paths"].items():
            for method, operation in methods.items():
                if any("AdminApiKey" in entry for entry in operation["security"]):
                    self.assertEqual(operation["x-required-permission"], ROUTES[method.upper(), path])
                    self.assertIn(operation["x-required-permission"], PERMISSIONS)
        permissions = self.client.get("/api-keys/permissions", headers=self.admin)
        self.assertEqual(permissions.status_code, 200, permissions.text)
        self.assertEqual({item["permission"] for item in permissions.json()["items"]}, set(PERMISSIONS))
        _, operator = self.key(["operations:read"])
        self.assertEqual(self.client.get("/metrics", headers=operator).status_code, 200)
        self.assertEqual(self.client.get("/sessions", headers=operator).status_code, 403)

    def test_rotation_overlap_expiry_revoke_and_stale_versions(self):
        path = self.catalog()
        issued, original = self.key(["curriculum:read"])
        key_id = issued["key"]["key_id"]
        rotated = self.client.post(f"/api-keys/{key_id}/rotate", headers=self.admin,
            json={"expected_version": 1, "overlap_seconds": 300})
        self.assertEqual(rotated.status_code, 200, rotated.text)
        body = rotated.json()
        replacement = {"X-API-Key": body["api_key"]}
        self.assertEqual(body["previous_key"]["status"], "retiring")
        self.assertEqual(body["key"]["rotated_from_id"], key_id)
        self.assertEqual(self.client.get(path, headers=original).status_code, 200)
        self.assertEqual(self.client.get(path, headers=replacement).status_code, 200)
        self.assertEqual(self.client.post(f"/api-keys/{key_id}/rotate", headers=self.admin,
            json={"expected_version": 1}).status_code, 409)
        with SessionLocal() as db:
            db.get(ManagedApiKey, key_id).expires_at = datetime.utcnow() - timedelta(seconds=1)
            db.commit()
        self.assertEqual(self.client.get(path, headers=original).status_code, 401)
        self.assertEqual(self.client.get(path, headers=replacement).status_code, 200)
        new_id = body["key"]["key_id"]
        revoked = self.client.post(f"/api-keys/{new_id}/revoke", headers=self.admin, json={"expected_version": 1})
        self.assertEqual(revoked.status_code, 200, revoked.text)
        self.assertEqual(revoked.json()["status"], "revoked")
        self.assertEqual(self.client.get(path, headers=replacement).status_code, 401)
        self.assertEqual(self.client.post(f"/api-keys/{new_id}/rotate", headers=self.admin,
            json={"expected_version": 2}).status_code, 409)

    def test_zero_overlap_disables_old_key_and_does_not_extend_expiry(self):
        path = self.catalog()
        expiry = (datetime.utcnow() + timedelta(hours=2)).isoformat() + "Z"
        issued, original = self.key(["curriculum:read"], expiry)
        result = self.client.post(f"/api-keys/{issued['key']['key_id']}/rotate", headers=self.admin,
            json={"expected_version": 1, "overlap_seconds": 0})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["key"]["expires_at"], issued["key"]["expires_at"])
        self.assertEqual(self.client.get(path, headers=original).status_code, 401)
        self.assertEqual(self.client.get(path, headers={"X-API-Key": result.json()["api_key"]}).status_code, 200)

    def test_delegation_cannot_escalate_permissions_or_lifetime_or_manage_stronger_keys(self):
        expiry = (datetime.utcnow() + timedelta(hours=1)).isoformat() + "Z"
        manager, manager_auth = self.key(["keys:manage", "results:read"], expiry)
        for permissions in (["*"], ["policy:write"]):
            denied = self.client.post("/api-keys", headers=manager_auth,
                json={"name": "Attempted escalation", "permissions": permissions})
            self.assertEqual(denied.status_code, 403)
        child, _ = self.key(["results:read"], (datetime.utcnow() + timedelta(days=10)).isoformat() + "Z", manager_auth)
        self.assertEqual(child["key"]["expires_at"], manager["key"]["expires_at"])
        stronger, _ = self.key(["*"])
        for action in ("revoke", "rotate"):
            self.assertEqual(self.client.post(f"/api-keys/{stronger['key']['key_id']}/{action}", headers=manager_auth,
                json={"expected_version": 1}).status_code, 403)

    def test_tenants_invalid_keys_scopes_and_expiry_fail_closed(self):
        issued, auth = self.key(["curriculum:read"])
        self.assertEqual(self.client.get(self.catalog(), headers=self.other_admin).status_code, 404)
        for action in ("revoke", "rotate"):
            self.assertEqual(self.client.post(f"/api-keys/{issued['key']['key_id']}/{action}", headers=self.other_admin,
                json={"expected_version": 1}).status_code, 404)
        for changes in ({"permissions": ["unknown:permission"]}, {"permissions": ["*", "keys:manage"]},
                        {"permissions": ["results:read", "results:read"]}, {"expires_at": "2020-01-01T00:00:00Z"},
                        {"expires_at": "2030-01-01T00:00:00"}):
            body = {"name": "Invalid", "permissions": ["results:read"], **changes}
            self.assertEqual(self.client.post("/api-keys", headers=self.admin, json=body).status_code, 422)
        path = self.catalog()
        self.assertEqual(self.client.get(path, headers={"X-API-Key": issued["api_key"][:-1] + "!"}).status_code, 401)
        with SessionLocal() as db:
            db.get(ManagedApiKey, issued["key"]["key_id"]).expires_at = datetime.utcnow() - timedelta(seconds=1)
            db.commit()
        self.assertEqual(self.client.get(path, headers=auth).status_code, 401)
        self.assertEqual(self.client.get("/api-keys").status_code, 401)

    def test_unregistered_context_is_denied_but_legacy_operator_key_still_works(self):
        issued, _ = self.key(["*"])
        with self.assertRaises(HTTPException) as denied:
            authorize(None, issued["api_key"], None, admin=True)
        self.assertEqual(denied.exception.status_code, 403)
        self.assertEqual(authorize(None, issued["api_key"], None, permission="results:read").key_id, issued["key"]["key_id"])
        self.assertEqual(authorize(None, self.admin["X-API-Key"], None, admin=True).permissions, frozenset({"*"}))

    def test_revoking_issuer_key_preserves_separately_issued_candidate_tokens(self):
        issued, auth = self.key(["sessions:write"])
        session = self.create()  # existing operator key remains compatible
        result = self.client.post("/sessions", headers=auth, json={"candidate_id": uuid.uuid4().hex,
            "privacy_notice_version": "test", "lawful_basis_reference": "test-record"})
        self.assertEqual(result.status_code, 201, result.text)
        token, session_id = result.json()["session_token"], result.json()["session_id"]
        self.client.post(f"/api-keys/{issued['key']['key_id']}/revoke", headers=self.admin, json={"expected_version": 1})
        self.assertEqual(self.client.get(f"/sessions/{session_id}", headers={"X-Session-Token": token}).status_code, 200)
        self.assertEqual(self.client.get(f"/sessions/{session['session_id']}", headers=self.token(session)).status_code, 200)

    def test_websocket_access_requires_monitoring_permission_and_revocation_blocks_delivery(self):
        _, reporter = self.key(["results:read"])
        with self.assertRaises(HTTPException) as denied:
            credentials(None, reporter["X-API-Key"], None)
        self.assertEqual(denied.exception.status_code, 403)
        issued, monitor = self.key(["sessions:read"])
        principal, _ = credentials(None, monitor["X-API-Key"], None)
        manager = ConnectionManager()
        socket = type("Socket", (), {"send_json": AsyncMock(), "close": AsyncMock()})()
        manager.register(socket, principal)
        event = {"organization_id": "default", "session_id": 1, "data": {"type": "session_update"}}
        asyncio.run(manager.deliver(event))
        socket.send_json.assert_awaited_once()
        socket.send_json.reset_mock()
        self.client.post(f"/api-keys/{issued['key']['key_id']}/revoke", headers=self.admin, json={"expected_version": 1})
        asyncio.run(manager.deliver(event))
        socket.send_json.assert_not_awaited()
        socket.close.assert_awaited_once_with(code=1008)
        self.assertNotIn(socket, manager.connections)

    def test_reporting_grading_and_wildcard_keys_follow_actual_result_routes(self):
        # Exercise real completed-attempt responses, not only a permission lookup.
        import test_learning_performance as learning
        learning.LearningPerformanceTests.setUp(self)
        learning.LearningPerformanceTests.attempt(self)
        learning.LearningPerformanceTests.close(self, {"q0": 0})
        _, reporter = self.key(["results:read"])
        _, grader = self.key(["grades:write"])
        _, unrestricted = self.key(["*"])
        self.assertEqual(self.client.get(self.path + "/performance", headers=reporter).status_code, 200)
        self.assertEqual(self.client.put(self.path + "/grades", headers=reporter,
            json={"expected_revision": 0, "grades": []}).status_code, 403)
        self.assertEqual(self.client.put(self.path + "/grades", headers=grader,
            json={"expected_revision": 0, "grades": []}).status_code, 200)
        self.assertEqual(self.client.get(self.path + "/performance", headers=unrestricted).status_code, 200)
        self.assertEqual(self.client.get("/api-keys", headers=unrestricted).status_code, 200)
