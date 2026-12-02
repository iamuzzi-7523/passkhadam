import os
import sys
import uuid
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.main import app, on_startup
from app.models.db import (
    SessionLocal,
    DBUser,
    DBEmployerOrganization,
    DBCategoryAuthorizationRequest,
    DBGovernmentOfficer,
    DBWorkerProfile,
    DBWorkerCredential,
)

client = TestClient(app)
client_no_raise = TestClient(app, raise_server_exceptions=False)


def _login_demo(test_client: TestClient, role: str) -> dict:
    resp = test_client.post(f"/api/v1/auth/demo-login/{role}")
    assert resp.status_code == 200, f"demo-login {role} failed: {resp.text}"
    return resp.json()


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _register_and_activate_employer(test_client: TestClient, admin_headers: dict, tag: str, extra_fields: dict = None):
    email = f"emp_{tag}@example.com"
    reg_payload = {
        "full_name": f"Owner {tag}",
        "email": email,
        "phone": "+91 9811122233",
        "contact_phone": "+91 9811122244",
        "password": "TestPassword123!",
        "role": "EMPLOYER",
        "organization_name": f"Test BuildCorp {tag}",
        "contact_person": f"Rohan Mehta {tag}",
        "registration_number": f"U45200MH2024PTC{tag[:6].upper()}",
        "registration_ref_number": f"MCA-REF-{tag[:8].upper()}",
        "business_type": "Private Limited",
        "nature_of_business": "Heavy Civil & MEP",
        "business_address": "Plot 42, MIDC Andheri East, Mumbai, MH",
        "state_code": "MH",
        "expected_workforce": 120,
        "categories_requested": ["Crane Operator"],
    }
    if extra_fields:
        reg_payload.update(extra_fields)

    reg_resp = test_client.post("/api/v1/auth/register", json=reg_payload)
    assert reg_resp.status_code == 200, f"Employer register failed: {reg_resp.text}"

    db = SessionLocal()
    try:
        org = db.query(DBEmployerOrganization).filter(
            DBEmployerOrganization.official_email == email
        ).first()
        assert org is not None
        org_id = org.id
    finally:
        db.close()

    rev_resp = test_client.post(
        f"/api/v1/admin/organizations/{org_id}/review",
        json={"action": "APPROVE", "reason": "Corporate verification passed"},
        headers=admin_headers,
    )
    assert rev_resp.status_code == 200, f"Org approve failed: {rev_resp.text}"
    raw_token = rev_resp.json().get("raw_token")
    assert raw_token

    act_resp = test_client.post(
        "/api/v1/employer/activate",
        json={"activation_token": raw_token, "password": "TestPassword123!"},
    )
    assert act_resp.status_code == 200, f"Employer activate failed: {act_resp.text}"

    login_resp = test_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "TestPassword123!"},
    )
    assert login_resp.status_code == 200, f"Employer login failed: {login_resp.text}"
    emp_token = login_resp.json()["access_token"]
    return org_id, _headers(emp_token), email


# =============================================================================
# ISSUE 2: Employer Trade/Experience Credential Issuance & CORS on 500
# =============================================================================

def test_issue2_employer_issue_trade_skill_and_experience_credentials():
    emp_auth = _login_demo(client, "EMPLOYER")
    emp_headers = _headers(emp_auth["access_token"])

    db = SessionLocal()
    try:
        worker = db.query(DBWorkerProfile).filter(DBWorkerProfile.did.isnot(None)).first()
        assert worker is not None, "Expected seeded worker with DID"
        worker_did = worker.did
    finally:
        db.close()

    # Issue "Verified Trade Skill / Competency" with comma-separated skills string
    res_skill = client.post(
        "/api/v1/employer/credentials/issue",
        json={
            "worker_did": f"  {worker_did}  ",
            "title": "  Verified Trade Skill / Competency  ",
            "credential_type": "Skill",
            "skills": "Masonry, Blueprint Reading, Safety Compliance",
            "metadata": {"site": "Metro Line 3", "supervisor": "A. Verma"},
            "valid_days": 365,
        },
        headers=emp_headers,
    )
    assert res_skill.status_code == 200, f"Skill credential issue failed: {res_skill.text}"
    body = res_skill.json()
    assert body["id"].startswith("cred-emp-")
    assert body["title"] == "Verified Trade Skill / Competency"
    assert body["type"] == "Skill"
    assert body["issuer_role"] == "EMPLOYER"
    assert body["status"] == "VALID"
    assert body["worker_did"] == worker_did
    assert body["skills"] == ["Masonry", "Blueprint Reading", "Safety Compliance"]
    assert body["metadata"]["site"] == "Metro Line 3"
    assert body["anchored"] is True
    assert body["created_at"]
    assert body["expires_at"]

    # Issue Experience credential with list skills
    res_exp = client.post(
        "/api/v1/employer/credentials/issue",
        json={
            "worker_did": worker_did,
            "title": "Senior Structural Welder Experience",
            "credential_type": "Experience",
            "skills": ["TIG Welding", "Rigging"],
            "valid_days": 730,
        },
        headers=emp_headers,
    )
    assert res_exp.status_code == 200, f"Experience credential issue failed: {res_exp.text}"
    assert res_exp.json()["skills"] == ["TIG Welding", "Rigging"]

    # Verify persisted cleanly in DBWorkerCredential
    db = SessionLocal()
    try:
        c1 = db.query(DBWorkerCredential).filter(DBWorkerCredential.credential_id == body["id"]).first()
        c2 = db.query(DBWorkerCredential).filter(DBWorkerCredential.credential_id == res_exp.json()["id"]).first()
        assert c1 is not None and c2 is not None
        db.delete(c1)
        db.delete(c2)
        db.commit()
    finally:
        db.close()


def test_issue2_validation_unapproved_org_and_cors_on_500():
    tag = uuid.uuid4().hex[:8]
    emp_auth = _login_demo(client, "EMPLOYER")
    emp_headers = _headers(emp_auth["access_token"])

    db = SessionLocal()
    try:
        worker = db.query(DBWorkerProfile).filter(DBWorkerProfile.did.isnot(None)).first()
        worker_did = worker.did
    finally:
        db.close()

    # Blank title -> 400
    bad_title = client.post(
        "/api/v1/employer/credentials/issue",
        json={"worker_did": worker_did, "title": "   ", "credential_type": "Skill"},
        headers=emp_headers,
    )
    assert bad_title.status_code == 400

    # Non-existent worker DID -> 404
    missing_did = client.post(
        "/api/v1/employer/credentials/issue",
        json={"worker_did": "did:passkhadam:worker:0x0000000000000000", "title": "Mason Skill"},
        headers=emp_headers,
    )
    assert missing_did.status_code == 404

    # Unapproved (PENDING_REVIEW) employer -> 403
    unapproved_email = f"unapp_{tag}@example.com"
    reg_res = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Pending Employer",
            "email": unapproved_email,
            "phone": "+91 9822233344",
            "password": "TestPassword123!",
            "role": "EMPLOYER",
            "organization_name": f"Pending Org {tag}",
        },
    )
    assert reg_res.status_code == 200
    unapp_token = reg_res.json()["access_token"]
    unapp_issue = client.post(
        "/api/v1/employer/credentials/issue",
        json={"worker_did": worker_did, "title": "Trade Skill"},
        headers=_headers(unapp_token),
    )
    assert unapp_issue.status_code == 403

    # Verify global_exception_handler preserves CORS headers on 500 responses
    async def _boom_route():
        raise RuntimeError("Simulated unhandled DB error")

    app.add_api_route("/_test_issue2_500_cors", _boom_route, methods=["GET"])
    try:
        err_resp = client_no_raise.get("/_test_issue2_500_cors", headers={"Origin": "http://localhost:5173"})
        assert err_resp.status_code == 500
        assert err_resp.headers.get("access-control-allow-origin") == "http://localhost:5173"
        assert err_resp.headers.get("access-control-allow-credentials") == "true"
    finally:
        app.router.routes = [r for r in app.router.routes if getattr(r, "path", None) != "/_test_issue2_500_cors"]


# =============================================================================
# ISSUE 3: Admin Suspend Government Officer (ACTIVE -> SUSPENDED)
# =============================================================================

def test_issue3_officer_provision_activate_resend_suspend_reactivate_lifecycle():
    tag = uuid.uuid4().hex[:8]
    officer_email = f"officer_{tag}@labour.gov.in"
    admin_auth = _login_demo(client, "ADMIN")
    admin_headers = _headers(admin_auth["access_token"])

    # 1. Provision officer -> PROVISIONED
    prov_resp = client.post(
        "/api/v1/admin/government-officers",
        json={
            "full_name": f"Inspector {tag}",
            "official_email": officer_email,
            "phone": "+91 9833344455",
            "department": "Labour Welfare",
            "designation": "Assistant Commissioner",
            "authority_level": "STATE",
            "state": "Karnataka",
        },
        headers=admin_headers,
    )
    assert prov_resp.status_code in (200, 201), f"Provision failed: {prov_resp.text}"
    officer = prov_resp.json()
    officer_id = officer["id"]
    assert officer["status"] == "PROVISIONED"

    # 2. Resend activation token -> preserves PROVISIONED & issues valid token
    resend_resp = client.post(
        f"/api/v1/admin/government-officers/{officer_id}/resend-activation",
        headers=admin_headers,
    )
    assert resend_resp.status_code == 200, f"Resend failed: {resend_resp.text}"
    raw_token = resend_resp.json()["raw_token"]
    assert raw_token

    # 3. Officer activates -> ACTIVE
    act_resp = client.post(
        "/api/v1/government/activate",
        json={"token": raw_token, "password": "OfficerPassword123!"},
    )
    assert act_resp.status_code == 200, f"Officer activate failed: {act_resp.text}"
    assert act_resp.json()["status"] == "ACTIVE"

    # Verify officer can log in and call /api/v1/government/profile/me
    gov_login = client.post(
        "/api/v1/auth/login",
        json={"email": officer_email, "password": "OfficerPassword123!"},
    )
    assert gov_login.status_code == 200, f"Officer login failed: {gov_login.text}"
    gov_headers = _headers(gov_login.json()["access_token"])
    assert client.get("/api/v1/government/profile/me", headers=gov_headers).status_code == 200

    # 4. Admin suspends ACTIVE officer (POST /status) -> SUSPENDED
    susp_resp = client.post(
        f"/api/v1/admin/government-officers/{officer_id}/status",
        json={"status": "SUSPENDED", "reason": "Pending disciplinary review"},
        headers=admin_headers,
    )
    assert susp_resp.status_code == 200, f"Suspend failed: {susp_resp.text}"
    assert susp_resp.json()["status"] == "SUSPENDED"
    assert susp_resp.json()["suspension_reason"] == "Pending disciplinary review"

    # Verify DBUser synced and officer locked out
    db = SessionLocal()
    try:
        db_off = db.query(DBGovernmentOfficer).filter(DBGovernmentOfficer.id == officer_id).first()
        db_usr = db.query(DBUser).filter(DBUser.email == officer_email).first()
        assert db_off.status == "SUSPENDED"
        assert db_usr is not None and db_usr.status == "SUSPENDED"
    finally:
        db.close()

    assert client.get("/api/v1/government/profile/me", headers=gov_headers).status_code == 403

    # 5. Reactivate via PATCH /status with action alias -> ACTIVE
    react_resp = client.patch(
        f"/api/v1/admin/government-officers/{officer_id}/status",
        json={"action": "REACTIVATE"},
        headers=admin_headers,
    )
    assert react_resp.status_code == 200, f"Reactivate failed: {react_resp.text}"
    assert react_resp.json()["status"] == "ACTIVE"
    assert react_resp.json()["suspension_reason"] is None
    assert client.get("/api/v1/government/profile/me", headers=gov_headers).status_code == 200

    # 6. Suspend via POST .../suspend alias + PUT .../status
    alias_susp = client.post(
        f"/api/v1/admin/government-officers/{officer_id}/suspend",
        json={"reason": "Routine compliance hold"},
        headers=admin_headers,
    )
    assert alias_susp.status_code == 200
    assert alias_susp.json()["status"] == "SUSPENDED"

    put_react = client.put(
        f"/api/v1/admin/government-officers/{officer_id}/status",
        json={"status": "ACTIVE"},
        headers=admin_headers,
    )
    assert put_react.status_code == 200
    assert put_react.json()["status"] == "ACTIVE"


def test_issue3_seed_officer_gov_maharashtra_stays_suspended_across_startup():
    admin_auth = _login_demo(client, "ADMIN")
    admin_headers = _headers(admin_auth["access_token"])

    db = SessionLocal()
    try:
        seed_off = db.query(DBGovernmentOfficer).filter(
            DBGovernmentOfficer.official_email == "gov@maharashtra.gov.in"
        ).first()
        assert seed_off is not None
        seed_id = seed_off.id
        orig_status = seed_off.status
    finally:
        db.close()

    try:
        susp_resp = client.post(
            f"/api/v1/admin/government-officers/{seed_id}/status",
            json={"status": "SUSPENDED", "reason": "Verify persistence across startup"},
            headers=admin_headers,
        )
        assert susp_resp.status_code == 200
        assert susp_resp.json()["status"] == "SUSPENDED"

        # Re-run startup seeder and verify officer status is NOT reverted back to ACTIVE
        on_startup()

        check_resp = client.get(
            f"/api/v1/admin/government-officers/{seed_id}",
            headers=admin_headers,
        )
        assert check_resp.status_code == 200
        assert check_resp.json()["status"] == "SUSPENDED"
    finally:
        client.post(
            f"/api/v1/admin/government-officers/{seed_id}/status",
            json={"status": orig_status if orig_status in ("ACTIVE", "INACTIVE") else "ACTIVE"},
            headers=admin_headers,
        )


# =============================================================================
# ISSUE 4: Employer Category Request "More Info Required" Loop
# =============================================================================

def test_issue4_category_more_info_required_full_roundtrip():
    tag = uuid.uuid4().hex[:8]
    admin_auth = _login_demo(client, "ADMIN")
    admin_headers = _headers(admin_auth["access_token"])

    org_id, emp_headers, _ = _register_and_activate_employer(client, admin_headers, tag)
    _, other_emp_headers, _ = _register_and_activate_employer(client, admin_headers, f"other_{tag}")

    # Submit category request
    cat_res = client.post(
        "/api/v1/employer/request-category",
        json={"category": "Tower Crane Operator", "reason": "Metro depot erection"},
        headers=emp_headers,
    )
    assert cat_res.status_code == 200, f"Category request failed: {cat_res.text}"
    req_id = cat_res.json()["request_id"]

    # 1. Admin requests more info
    admin_prompt = "Upload ISO safety crane certification and supervisor license ID."
    ask_resp = client.post(
        f"/api/v1/admin/category-requests/{req_id}/review",
        json={"action": "REQUEST_MORE_INFO", "requested_information": admin_prompt},
        headers=admin_headers,
    )
    assert ask_resp.status_code == 200, f"Admin REQUEST_MORE_INFO failed: {ask_resp.text}"
    ask_body = ask_resp.json()
    assert ask_body["status"] == "MORE_INFO_REQUIRED"
    assert ask_body["requested_information"] == admin_prompt
    assert ask_body["review_reason"] == admin_prompt
    assert len(ask_body["clarification_history"]) == 1
    assert ask_body["clarification_history"][0]["role"] == "ADMIN"

    # 2. Employer fetches /api/v1/employer/categories and sees exact prompt & status
    emp_list = client.get("/api/v1/employer/categories", headers=emp_headers)
    assert emp_list.status_code == 200
    matching = [r for r in emp_list.json() if r["id"] == req_id]
    assert len(matching) == 1
    assert matching[0]["status"] == "MORE_INFO_REQUIRED"
    assert matching[0]["requested_information"] == admin_prompt
    assert matching[0]["review_reason"] == admin_prompt
    assert len(matching[0]["clarification_history"]) == 1

    # 3. Ownership & input validation checks
    forbidden_resp = client.post(
        f"/api/v1/employer/categories/{req_id}/respond",
        json={"employer_response": "Unauthorized spoof"},
        headers=other_emp_headers,
    )
    assert forbidden_resp.status_code == 403

    empty_resp = client.post(
        f"/api/v1/employer/categories/{req_id}/respond",
        json={"employer_response": "   "},
        headers=emp_headers,
    )
    assert empty_resp.status_code in (400, 422)

    # 4. Employer submits clarification -> transitions MORE_INFO_REQUIRED -> PENDING_REVIEW
    emp_clarification = "ISO-9001 Cert #CRN-8821 verified; 12 licensed crane operators assigned."
    resp1 = client.post(
        f"/api/v1/employer/categories/{req_id}/respond",
        json={
            "employer_response": emp_clarification,
            "supporting_documents": ["https://docs.example.com/crane-iso-8821.pdf"],
        },
        headers=emp_headers,
    )
    assert resp1.status_code == 200, f"Employer respond failed: {resp1.text}"
    r1_body = resp1.json()
    assert r1_body["status"] == "PENDING_REVIEW"
    assert r1_body["is_active_scope"] is False
    assert r1_body["requested_information"] == admin_prompt
    assert r1_body["employer_response"] == emp_clarification
    assert r1_body["employer_responded_at"] is not None
    assert len(r1_body["clarification_history"]) == 2
    assert r1_body["clarification_history"][1]["role"] == "EMPLOYER"
    assert r1_body["clarification_history"][1]["message"] == emp_clarification

    # Duplicate respond while PENDING_REVIEW -> 400
    dup_resp = client.post(
        f"/api/v1/employer/categories/{req_id}/respond",
        json={"employer_response": "Second submit before admin review"},
        headers=emp_headers,
    )
    assert dup_resp.status_code == 400

    # 5. Admin queues expose employer_response & history, and search matches employer_response
    pending_q = client.get("/api/v1/admin/pending-category-requests", headers=admin_headers)
    assert pending_q.status_code == 200
    found_pending = [r for r in pending_q.json() if r["id"] == req_id]
    assert len(found_pending) == 1
    assert found_pending[0]["employer_response"] == emp_clarification
    assert found_pending[0]["requested_information"] == admin_prompt

    search_q = client.get(
        "/api/v1/admin/category-requests",
        params={"status": "PENDING_REVIEW", "search": "CRN-8821"},
        headers=admin_headers,
    )
    assert search_q.status_code == 200
    assert any(r["id"] == req_id for r in search_q.json())

    # 6. Second Admin clarification loop + final APPROVE preserving full history
    second_prompt = "Confirm supervisor license expiry date."
    ask2 = client.post(
        f"/api/v1/admin/category-requests/{req_id}/review",
        json={"action": "REQUEST_MORE_INFO", "requested_information": second_prompt},
        headers=admin_headers,
    )
    assert ask2.status_code == 200
    assert ask2.json()["status"] == "MORE_INFO_REQUIRED"

    emp_clarification_2 = "Supervisor license #SUP-440 valid until 2028-12-31."
    resp2 = client.post(
        f"/api/v1/employer/category-requests/{req_id}/respond",
        json={"clarification": emp_clarification_2},
        headers=emp_headers,
    )
    assert resp2.status_code == 200
    assert resp2.json()["status"] == "PENDING_REVIEW"

    approve_resp = client.post(
        f"/api/v1/admin/category-requests/{req_id}/review",
        json={"action": "APPROVE", "reason": "All crane compliance docs verified"},
        headers=admin_headers,
    )
    assert approve_resp.status_code == 200
    final_body = approve_resp.json()
    assert final_body["status"] == "APPROVED"
    assert final_body["is_active_scope"] is True
    assert final_body["employer_response"] == emp_clarification_2
    assert final_body["requested_information"] == second_prompt
    assert len(final_body["clarification_history"]) == 5

    # 7. Reject path after employer clarification preserves history & response
    rej_cat_res = client.post(
        "/api/v1/employer/request-category",
        json={"category": "Scaffold Erector", "reason": "Tower staging"},
        headers=emp_headers,
    )
    assert rej_cat_res.status_code == 200
    rej_req_id = rej_cat_res.json()["request_id"]
    assert client.post(
        f"/api/v1/admin/category-requests/{rej_req_id}/review",
        json={"action": "REQUEST_MORE_INFO", "requested_information": "Provide harness test report"},
        headers=admin_headers,
    ).status_code == 200
    assert client.post(
        f"/api/v1/employer/categories/{rej_req_id}/more-info",
        json={"additional_info": "Harness report #H-102 attached"},
        headers=emp_headers,
    ).status_code == 200
    rej_final = client.post(
        f"/api/v1/admin/category-requests/{rej_req_id}/review",
        json={"action": "REJECT", "reason": "Harness test expired last year"},
        headers=admin_headers,
    )
    assert rej_final.status_code == 200
    rej_body = rej_final.json()
    assert rej_body["status"] == "REJECTED"
    assert rej_body["is_active_scope"] is False
    assert rej_body["employer_response"] == "Harness report #H-102 attached"
    assert rej_body["requested_information"] == "Provide harness test report"
    assert rej_body["review_reason"] == "Harness test expired last year"
    assert len(rej_body["clarification_history"]) == 3


# =============================================================================
# ISSUE 5: Admin Organization Standing Review Corporate Onboarding Details
# =============================================================================

def test_issue5_corporate_onboarding_distinct_fields_auth_register_and_admin_review():
    tag = uuid.uuid4().hex[:8]
    email = f"corp_auth_{tag}@example.com"
    pan_cin = f"U45200KA2024PTC{tag[:6].upper()}"
    reg_ref = f"MCAREF-{tag.upper()}"
    contact_person = f"Ananya Sharma {tag}"
    phone = "+91 9845011223"
    contact_phone = "+91 9845099887"

    admin_auth = _login_demo(client, "ADMIN")
    admin_headers = _headers(admin_auth["access_token"])

    reg_resp = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": f"Signer {tag}",
            "email": email,
            "phone": phone,
            "contact_phone": contact_phone,
            "password": "TestPassword123!",
            "role": "EMPLOYER",
            "organization_name": f"Zenith Infra Pvt Ltd {tag}",
            "contact_person": contact_person,
            "registration_number": pan_cin,
            "registration_ref_number": reg_ref,
            "registration_type": "CIN",
            "business_type": "Private Limited",
            "nature_of_business": "Urban Metro & Bridges",
            "business_address": "18 MG Road, Bengaluru, KA",
            "state_code": "KA",
            "expected_workforce": 240,
            "categories_requested": ["Mason", "Rigger"],
        },
    )
    assert reg_resp.status_code == 200, f"Register failed: {reg_resp.text}"

    # Inspect Admin Pending Organizations
    pending_res = client.get(
        "/api/v1/admin/pending-organizations",
        params={"search": pan_cin},
        headers=admin_headers,
    )
    assert pending_res.status_code == 200
    matches = [o for o in pending_res.json() if o.get("official_email") == email]
    assert len(matches) == 1
    org_row = matches[0]
    org_id = org_row["id"]

    assert org_row["name"] == f"Zenith Infra Pvt Ltd {tag}"
    assert org_row["contact_person"] == contact_person
    assert org_row["official_email"] == email
    assert org_row["official_phone"] == phone
    assert org_row["phone"] == phone
    assert org_row["contact_phone"] == contact_phone
    assert org_row["registration_number"] == pan_cin
    assert org_row["registration_ref_number"] == reg_ref
    assert org_row["business_type"] == "Private Limited"
    assert org_row["nature_of_business"] == "Urban Metro & Bridges"
    assert org_row["business_address"] == "18 MG Road, Bengaluru, KA"
    assert org_row["state_code"] == "KA"
    assert org_row["expected_workforce"] == 240

    # Inspect single organization detail endpoint
    detail_res = client.get(f"/api/v1/admin/organizations/{org_id}", headers=admin_headers)
    assert detail_res.status_code == 200
    detail_body = detail_res.json()
    assert detail_body["registration_number"] == pan_cin
    assert detail_body["registration_ref_number"] == reg_ref
    assert detail_body["contact_person"] == contact_person
    assert detail_body["official_email"] == email
    assert detail_body["official_phone"] == phone
    assert detail_body["contact_phone"] == contact_phone
    assert detail_body["business_address"] == "18 MG Road, Bengaluru, KA"

    # Review APPROVE and verify returned organization object also exposes all fields
    rev_res = client.post(
        f"/api/v1/admin/organizations/{org_id}/review",
        json={"action": "APPROVE", "reason": "Standing documents complete"},
        headers=admin_headers,
    )
    assert rev_res.status_code == 200
    rev_org = rev_res.json()["organization"]
    assert rev_org["status"] == "APPROVED"
    assert rev_org["registration_number"] == pan_cin
    assert rev_org["registration_ref_number"] == reg_ref
    assert rev_org["contact_person"] == contact_person
    assert rev_org["official_email"] == email
    assert rev_org["official_phone"] == phone
    assert rev_org["contact_phone"] == contact_phone
    assert rev_org["business_type"] == "Private Limited"
    assert rev_org["nature_of_business"] == "Urban Metro & Bridges"
    assert rev_org["business_address"] == "18 MG Road, Bengaluru, KA"

    # Preserve Resend Token behavior after approval
    resend_res = client.post(
        f"/api/v1/admin/resend-employer-activation/{org_id}",
        headers=admin_headers,
    )
    assert resend_res.status_code == 200
    assert resend_res.json()["raw_token"]


def test_issue5_corporate_onboarding_via_employer_register_organization():
    tag = uuid.uuid4().hex[:8]
    email = f"corp_emp_{tag}@example.com"
    pan_cin = f"AABCU9603R{tag[:4].upper()}"
    reg_ref = f"REGEMP-{tag.upper()}"

    admin_auth = _login_demo(client, "ADMIN")
    admin_headers = _headers(admin_auth["access_token"])

    reg_res = client.post(
        "/api/v1/employer/register-organization",
        json={
            "company_name": f"Horizon Contractors {tag}",
            "registration_number": pan_cin,
            "registration_ref_number": reg_ref,
            "registration_type": "PAN",
            "registration_authority": "Income Tax Dept",
            "contact_person": f"Vikram Nair {tag}",
            "email": email,
            "phone": "+91 9876012345",
            "contact_phone": "+91 9876054321",
            "business_type": "LLP",
            "nature_of_business": "Industrial Fabrication",
            "business_address": "Phase 2, Peenya Industrial Area, Bengaluru",
            "state_code": "KA",
            "expected_workforce": 85,
            "categories_requested": ["Fitter", "Welder"],
            "password": "TestPassword123!",
        },
    )
    assert reg_res.status_code in (200, 201), f"register-organization failed: {reg_res.text}"
    org_id = reg_res.json()["organization_id"]

    detail_res = client.get(f"/api/v1/admin/organizations/{org_id}", headers=admin_headers)
    assert detail_res.status_code == 200
    d = detail_res.json()
    assert d["name"] == f"Horizon Contractors {tag}"
    assert d["registration_number"] == pan_cin
    assert d["registration_ref_number"] == reg_ref
    assert d["registration_type"] == "PAN"
    assert d["registration_authority"] == "Income Tax Dept"
    assert d["contact_person"] == f"Vikram Nair {tag}"
    assert d["official_email"] == email
    assert d["official_phone"] == "+91 9876012345"
    assert d["contact_phone"] == "+91 9876054321"
    assert d["business_type"] == "LLP"
    assert d["nature_of_business"] == "Industrial Fabrication"
    assert d["business_address"] == "Phase 2, Peenya Industrial Area, Bengaluru"
    assert d["state_code"] == "KA"
    assert d["expected_workforce"] == 85
