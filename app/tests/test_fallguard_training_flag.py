"""The admin-set ``fallguard_trained`` flag on a caregiver: PUT /admin/caregivers/{id}/fallguard-training and the detail block."""

import uuid

import pytest

from app.db.models.audit import AdminAuditLog
from app.db.models.caregiver import CaregiverDocument, CaregiverSkill
from app.tests.factories import auth_headers, make_admin, make_caregiver

BASE = "/api/v1/admin/caregivers"


@pytest.fixture
def admin(db):
    return make_admin(db, roles=("verification",), password=None)


def audit_rows(db):
    db.expire_all()
    return db.query(AdminAuditLog).filter(AdminAuditLog.action.like("caregiver.fallguard%")).order_by(AdminAuditLog.created_at).all()


def put(client, admin, cg, trained, **extra):
    return client.put(f"{BASE}/{cg.id}/fallguard-training", json={"trained": trained, **extra}, headers=auth_headers(admin))


def test_an_admin_sets_and_clears_the_flag_and_each_change_is_audited(client, db, admin):
    cg = make_caregiver(db)
    assert cg.fallguard_trained is False
    r = put(client, admin, cg, True, reason="Completed the FallGuard course on 1 December")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["trained"] is True and body["trained_by"] == str(admin.id) and body["trained_at"]
    assert body["can_review_results"] is False and body["blocked_by"] == "not_a_clinician" and body["blocked_message"]
    db.refresh(cg)
    assert cg.fallguard_trained is True and cg.fallguard_trained_by == admin.id
    r = put(client, admin, cg, False, reason="Training expired")
    assert r.json()["trained"] is False and r.json()["trained_at"] is None and r.json()["trained_by"] is None
    rows = audit_rows(db)
    assert [(x.action, x.admin_user_id, x.entity_type, x.entity_id) for x in rows] == [
        ("caregiver.fallguard_training_set", admin.id, "caregiver", str(cg.id)),
        ("caregiver.fallguard_training_cleared", admin.id, "caregiver", str(cg.id))]
    assert rows[0].reason == "Completed the FallGuard course on 1 December" and rows[0].after == {"fallguard_trained": True}


def test_setting_the_value_it_already_has_changes_and_audits_nothing(client, db, admin):
    cg = make_caregiver(db)
    put(client, admin, cg, True)
    assert put(client, admin, cg, True).status_code == 200
    assert put(client, make_admin(db, roles=("verification",), password=None), cg, True).json()["trained_by"] == str(admin.id)
    assert len(audit_rows(db)) == 1
    other = make_caregiver(db)
    assert put(client, admin, other, False).status_code == 200 and len(audit_rows(db)) == 1


def test_the_detail_page_shows_whether_the_person_can_review_results(client, db, admin):
    cg = make_caregiver(db)
    db.add(CaregiverSkill(caregiver_id=cg.id, service_type="physiotherapist"))
    db.add(CaregiverDocument(caregiver_id=cg.id, document_type="license", document_name="l.pdf", file_path="a/b.pdf",
                             verification_status="verified", service_type="physiotherapist"))
    db.commit()
    detail = client.get(f"{BASE}/{cg.id}", headers=auth_headers(admin)).json()["fallguard"]
    assert detail == {"trained": False, "trained_at": None, "trained_by": None, "can_review_results": False,
                      "clinical_roles": ["physiotherapist"], "blocked_by": "not_trained",
                      "blocked_message": detail["blocked_message"]}
    put(client, admin, cg, True)
    detail = client.get(f"{BASE}/{cg.id}", headers=auth_headers(admin)).json()["fallguard"]
    assert detail["trained"] is True and detail["can_review_results"] is True and detail["blocked_by"] is None


def test_only_those_who_decide_applications_may_set_it_and_an_unknown_caregiver_is_404(client, db, admin):
    cg = make_caregiver(db)
    for roles in (("operations",), ("support",), ("finance",), ("clinical_reviewer",), ("read_only_analyst",)):
        assert put(client, make_admin(db, roles=roles, password=None), cg, True).status_code == 403, roles
    assert client.put(f"{BASE}/{cg.id}/fallguard-training", json={"trained": True}).status_code == 401
    assert make_admin(db, roles=("super_admin",), password=None) and put(client, make_admin(db, password=None), cg, True).status_code == 200
    assert client.put(f"{BASE}/{uuid.uuid4()}/fallguard-training", json={"trained": True}, headers=auth_headers(admin)).status_code == 404
    db.refresh(cg)
    assert cg.fallguard_trained is True and len(audit_rows(db)) == 1


def test_the_body_is_checked(client, db, admin):
    cg = make_caregiver(db)
    assert client.put(f"{BASE}/{cg.id}/fallguard-training", json={}, headers=auth_headers(admin)).status_code == 422
    assert client.put(f"{BASE}/{cg.id}/fallguard-training", json={"trained": "maybe"}, headers=auth_headers(admin)).status_code == 422
    assert client.put(f"{BASE}/{cg.id}/fallguard-training", json={"trained": True, "extra": 1}, headers=auth_headers(admin)).status_code == 422


def test_a_caregiver_cannot_set_their_own_flag(client, db):
    cg = make_caregiver(db)
    r = client.put(f"{BASE}/{cg.id}/fallguard-training", json={"trained": True}, headers=auth_headers(cg.user))
    assert r.status_code in (401, 403)
    db.refresh(cg)
    assert cg.fallguard_trained is False
