"""Partner-provisioned multi-tenant isolation, delegated permission toggling, and suspension."""
from datetime import datetime, timedelta
import uuid

from test_helpers import ServiceCase
from app.core.access_control import Principal, managed_key_active
from app.core.api_permissions import TENANT_PERMISSIONS
from app.core.database import SessionLocal
from app.models.data_models import AuditRecord


class TenantProvisioningTests(ServiceCase):
    def _partner(self, headers=None, expires_at=None):
        body = {"name": "Partner Provisioner", "permissions": ["tenants:manage"]}
        if expires_at:
            body["expires_at"] = expires_at
        res = self.client.post("/api-keys", headers=headers or self.admin, json=body)
        self.assertEqual(res.status_code, 201, res.text)
        return res.json(), {"X-API-Key": res.json()["api_key"]}

    def _provision(self, slug, name, headers, *, permissions=None, expires_at=None):
        body = {"slug": slug, "name": name}
        if permissions is not None:
            body["permissions"] = permissions
        if expires_at is not None:
            body["expires_at"] = expires_at
        res = self.client.post("/tenants", headers=headers, json=body)
        self.assertEqual(res.status_code, 201, res.text)
        data = res.json()
        return data, {"X-API-Key": data["api_key"]}

    def test_partner_can_provision_isolated_tenants_without_reading_tenant_data(self):
        _, partner = self._partner()
        t1, t1_admin = self._provision("school-alpha", "School Alpha", partner)
        t2, t2_admin = self._provision("school-beta", "School Beta", partner)

        self.assertNotEqual(t1["tenant"]["organization_id"], t2["tenant"]["organization_id"])
        self.assertEqual(set(t1["admin_key"]["permissions"]), set(TENANT_PERMISSIONS))
        self.assertNotIn("tenants:manage", t1["admin_key"]["permissions"])
        self.assertNotIn("*", t1["admin_key"]["permissions"])

        # Partner with only tenants:manage can list/inspect its own tenants, never read tenant exam/session data.
        listed = self.client.get("/tenants", headers=partner)
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertGreaterEqual(len(listed.json()["items"]), 2)
        self.assertNotIn(t1["api_key"], listed.text)
        self.assertEqual(self.client.get(f"/tenants/{t1['tenant']['tenant_id']}", headers=partner).status_code, 200)
        self.assertEqual(self.client.get("/sessions", headers=partner).status_code, 403)
        self.assertEqual(self.client.get("/knowledge/exams", headers=partner).status_code, 403)

        # Tenant A & B each create sessions, scoring rules, and exam policies; neither sees the other's data.
        s1 = self.client.post("/sessions", headers=t1_admin, json={
            "candidate_id": "learner-a", "privacy_notice_version": "v1", "lawful_basis_reference": "alpha-policy",
        })
        s2 = self.client.post("/sessions", headers=t2_admin, json={
            "candidate_id": "learner-b", "privacy_notice_version": "v1", "lawful_basis_reference": "beta-policy",
        })
        self.assertEqual(s1.status_code, 201, s1.text)
        self.assertEqual(s2.status_code, 201, s2.text)
        sid1, sid2 = s1.json()["session_id"], s2.json()["session_id"]
        self.assertEqual(s1.json()["organization_id"], t1["tenant"]["organization_id"])
        self.assertEqual(s2.json()["organization_id"], t2["tenant"]["organization_id"])

        self.assertEqual(self.client.put("/sessions/scoring-config", headers=t1_admin, json={"tab_switch_points": 17}).status_code, 200)
        self.assertEqual(self.client.get("/sessions/scoring-config", headers=t2_admin).json()["tab_switch_points"], 5)

        policy = self.client.get("/exam-attempts/default-policy", headers=t1_admin).json()
        policy["policy"]["violation_score_limit"] = 42
        self.assertEqual(self.client.put("/exam-attempts/default-policy", headers=t1_admin, json=policy).status_code, 200)
        self.assertEqual(self.client.get("/exam-attempts/default-policy", headers=t2_admin).json()["policy"]["violation_score_limit"], 20)

        self.assertEqual(self.client.get(f"/sessions/{sid2}", headers=t1_admin).status_code, 404)
        self.assertEqual(self.client.get(f"/sessions/{sid1}", headers=t2_admin).status_code, 404)
        self.assertEqual([item["session_id"] for item in self.client.get("/sessions", headers=t1_admin).json()], [sid1])
        self.assertEqual([item["session_id"] for item in self.client.get("/sessions", headers=t2_admin).json()], [sid2])

    def test_tenant_admin_can_toggle_subkey_permissions_and_cannot_escalate(self):
        _, partner = self._partner()
        t1, t1_admin = self._provision("acme-academy", "Acme Academy", partner)
        t2, t2_admin = self._provision("zenith-academy", "Zenith Academy", partner)

        # Child tenant admin toggles specific permissions for its own sub-keys.
        proctor_key_res = self.client.post("/api-keys", headers=t1_admin, json={
            "name": "Proctor Viewer",
            "permissions": ["sessions:read", "evidence:read"],
        })
        self.assertEqual(proctor_key_res.status_code, 201, proctor_key_res.text)
        proctor_id = proctor_key_res.json()["key"]["key_id"]
        proctor_auth = {"X-API-Key": proctor_key_res.json()["api_key"]}

        # Sub-key can read Tenant 1 sessions, cannot mutate policy or read Tenant 2.
        s1 = self.client.post("/sessions", headers=t1_admin, json={
            "candidate_id": "stud-1", "privacy_notice_version": "v1", "lawful_basis_reference": "acme-policy",
        }).json()
        s2 = self.client.post("/sessions", headers=t2_admin, json={
            "candidate_id": "stud-2", "privacy_notice_version": "v1", "lawful_basis_reference": "zenith-policy",
        }).json()
        self.assertEqual(self.client.get(f"/sessions/{s1['session_id']}", headers=proctor_auth).status_code, 200)
        self.assertEqual(self.client.get(f"/sessions/{s2['session_id']}", headers=proctor_auth).status_code, 404)
        self.assertEqual(self.client.put("/sessions/scoring-config", headers=proctor_auth, json={"tab_switch_points": 9}).status_code, 403)

        # Child tenant admin can rotate and revoke its own sub-keys; Tenant 2 gets 404.
        self.assertEqual(self.client.post(f"/api-keys/{proctor_id}/rotate", headers=t2_admin, json={"expected_version": 1}).status_code, 404)
        rot = self.client.post(f"/api-keys/{proctor_id}/rotate", headers=t1_admin, json={"expected_version": 1, "overlap_seconds": 0})
        self.assertEqual(rot.status_code, 200, rot.text)
        self.assertEqual(self.client.get(f"/sessions/{s1['session_id']}", headers=proctor_auth).status_code, 401)
        new_id = rot.json()["key"]["key_id"]
        self.assertEqual(self.client.post(f"/api-keys/{new_id}/revoke", headers=t1_admin, json={"expected_version": 1}).status_code, 200)

        # Child tenant cannot call /tenants or escalate to tenants:manage / '*'.
        self.assertEqual(self.client.get("/tenants", headers=t1_admin).status_code, 403)
        self.assertEqual(self.client.post("/tenants", headers=t1_admin, json={"slug": "sub-tenant", "name": "Sub"}).status_code, 403)
        self.assertEqual(self.client.post("/api-keys", headers=t1_admin, json={"name": "Esc", "permissions": ["tenants:manage"]}).status_code, 403)
        self.assertEqual(self.client.post("/api-keys", headers=t1_admin, json={"name": "Esc2", "permissions": ["*"]}).status_code, 403)
        for bad_perm in (["tenants:manage"], ["*"], ["sessions:read", "sessions:read"], ["nonexistent:perm"]):
            self.assertEqual(self.client.post("/tenants", headers=partner, json={
                "slug": "bad-" + uuid.uuid4().hex[:6], "name": "Bad", "permissions": bad_perm,
            }).status_code, 422)

    def test_suspension_reactivation_bootstrap_keys_and_parent_isolation(self):
        _, partner = self._partner()
        _, other_partner = self._partner(headers=self.other_admin)

        t1, t1_admin = self._provision("shared-slug", "Default Child", partner)
        t1_id = t1["tenant"]["tenant_id"]
        sub = self.client.post("/api-keys", headers=t1_admin, json={"name": "Sub", "permissions": ["sessions:read"]}).json()
        sub_auth = {"X-API-Key": sub["api_key"]}
        t2, t2_admin = self._provision("shared-slug", "Other Child", other_partner)
        self.assertNotEqual(t1_id, t2["tenant"]["tenant_id"])

        # Duplicate slug under same parent -> 409.
        self.assertEqual(self.client.post("/tenants", headers=partner, json={"slug": "shared-slug", "name": "Dup"}).status_code, 409)
        # Cross-parent tenant access -> 404.
        self.assertEqual(self.client.get(f"/tenants/{t1_id}", headers=other_partner).status_code, 404)
        self.assertEqual(self.client.post(f"/tenants/{t1_id}/keys", headers=other_partner, json={"name": "Hijack"}).status_code, 404)
        self.assertEqual(self.client.post(f"/tenants/{t1_id}/suspend", headers=other_partner, json={"expected_version": 1}).status_code, 404)

        # Stale version -> 409.
        self.assertEqual(self.client.post(f"/tenants/{t1_id}/suspend", headers=partner, json={"expected_version": 99}).status_code, 409)

        # Suspend Tenant 1: admin key, sub-key, new key issuance, and websocket active check all fail closed; Tenant 2 keeps working.
        suspended = self.client.post(f"/tenants/{t1_id}/suspend", headers=partner, json={"expected_version": 1})
        self.assertEqual(suspended.status_code, 200, suspended.text)
        self.assertEqual(suspended.json()["status"], "suspended")
        self.assertEqual(self.client.get("/sessions", headers=t1_admin).status_code, 401)
        self.assertEqual(self.client.get("/sessions", headers=sub_auth).status_code, 401)
        self.assertFalse(managed_key_active(Principal(t1_id, "admin", "api-key:" + sub["key"]["key_id"], frozenset({"sessions:read"}), sub["key"]["key_id"])))
        self.assertEqual(self.client.post(f"/tenants/{t1_id}/keys", headers=partner, json={"name": "Blocked"}).status_code, 409)
        self.assertEqual(self.client.get("/sessions", headers=t2_admin).status_code, 200)

        # Reactivate Tenant 1 and issue a recovery bootstrap key.
        reactivated = self.client.post(f"/tenants/{t1_id}/activate", headers=partner, json={"expected_version": suspended.json()["version"]})
        self.assertEqual(reactivated.status_code, 200, reactivated.text)
        self.assertEqual(reactivated.json()["status"], "active")
        self.assertEqual(self.client.get("/sessions", headers=t1_admin).status_code, 200)
        self.assertEqual(self.client.get("/sessions", headers=sub_auth).status_code, 200)

        recovery = self.client.post(f"/tenants/{t1_id}/keys", headers=partner, json={
            "name": "Recovery Key", "permissions": ["sessions:read", "keys:manage"],
        })
        self.assertEqual(recovery.status_code, 201, recovery.text)
        self.assertEqual(self.client.get("/sessions", headers={"X-API-Key": recovery.json()["api_key"]}).status_code, 200)

        with SessionLocal() as db:
            actions = [row.action for row in db.query(AuditRecord).filter_by(organization_id="default").all()]
            for expected in ("tenant_created", "tenant_suspended", "tenant_activated", "tenant_key_created"):
                self.assertIn(expected, actions)

    def test_partner_key_expiry_caps_provisioned_tenant_key_expiry(self):
        partner_exp = (datetime.utcnow() + timedelta(hours=1)).isoformat() + "Z"
        _, partner = self._partner(expires_at=partner_exp)
        long_exp = (datetime.utcnow() + timedelta(days=30)).isoformat() + "Z"
        t1, _ = self._provision("capped-tenant", "Capped Tenant", partner, expires_at=long_exp)
        self.assertIsNotNone(t1["admin_key"]["expires_at"])
        self.assertLessEqual(
            datetime.fromisoformat(t1["admin_key"]["expires_at"].replace("Z", "")),
            datetime.fromisoformat(partner_exp.replace("Z", "")) + timedelta(seconds=1),
        )
