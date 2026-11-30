"""Specialist providers: role-specific licences, the approval rule per granted role, the owner's role rules, the admin's role
filters and summary, the caregiver's documents, and the specialist rows of the service catalogue."""

import io

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.db.models.audit import AdminAuditLog
from app.db.models.caregiver import Caregiver, CaregiverDocument, CaregiverSkill
from app.db.models.service_catalog import ServiceCatalog
from app.tests.booking_fixtures import make_prices
from app.tests.factories import auth_headers, make_admin, make_caregiver, make_patient
from app.tests.test_caregiver_approval import BASE, make_doc, make_ready  # noqa: F401

ROLES = "/api/v1/admin/provider-roles"
UPLOAD = "/api/v1/caregiver/documents/upload"
DOCS = "/api/v1/caregiver/documents"
SPECIALIST_TYPES = ("doctor", "physiotherapist", "nutritionist")


@pytest.fixture
def admin(db):
    return make_admin(db)


def ready(db, role, *, doc_role="same", applying=None, doc_status="verified"):
    """A caregiver who meets every approval condition except what the test changes: one granted role, one licence."""
    cg = make_ready(db, applying_as=applying)
    db.query(CaregiverDocument).filter_by(caregiver_id=cg.id).delete()
    db.query(CaregiverSkill).filter_by(caregiver_id=cg.id).delete()
    db.add(CaregiverSkill(caregiver_id=cg.id, service_type=role))
    if doc_role is not None:
        make_doc(db, cg, "license", doc_status, service_type=role if doc_role == "same" else (None if doc_role == "none" else doc_role))
    db.commit()
    return cg


def unmet(r):
    return [(u["code"], u["message"]) for u in r.json()["detail"]["unmet"]]


# --- migration and the catalogue ------------------------------------------------------------------------------------------


def test_0040_follows_0039_and_the_history_has_one_head():
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    assert scripts.get_revision("0040_specialist_providers").down_revision == "0039_care_notes_append_only"
    assert len(scripts.get_heads()) == 1


def test_specialist_rows_have_a_60_minute_default_visit_and_no_standalone_booking(db, client):
    rows = {r.service_type: r for r in db.query(ServiceCatalog)}
    for t in SPECIALIST_TYPES:
        # the nutritionist keeps the 30-minute shortest booking the owner set in 0027; a 60-minute visit fits all three; the maximum stays 1440 so pricing and enabling one later never caps it
        assert (rows[t].min_minutes, rows[t].step_minutes, rows[t].max_minutes) == (30 if t == "nutritionist" else 60, 30, 1440), t
        assert rows[t].enabled is False
    assert rows["nutritionist"].display_name == "Nutritionist / Dietitian visit"


def test_a_specialist_without_a_price_is_never_offered_or_priced(db, client):
    make_prices(db, enable_services=False, multipliers={"nurse": 1.0})  # a price list with no multiplier for the specialists
    patient = make_patient(db)
    listed = client.get("/api/v1/booking/services", headers=auth_headers(patient.user)).json()["services"]
    assert [s["service_type"] for s in listed] == ["nurse"]
    for t in SPECIALIST_TYPES:
        r = client.post("/api/v1/booking/preview", json={"service_type": t, "duration_hours": 1})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "service_unavailable", (t, r.text)


def test_even_switched_on_a_specialist_without_a_price_stays_not_bookable(db, client, admin):
    make_prices(db, enable_services=False, multipliers={"nurse": 1.0})
    r = client.put("/api/v1/admin/service-catalog/physiotherapist", headers=auth_headers(admin), json=dict(
        enabled=True, display_name="Physiotherapy visit", mode="home", min_minutes=60, step_minutes=30,
        max_minutes=1440, sort_order=30))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "service_has_no_price"
    listing = {s["service_type"]: s for s in client.get("/api/v1/admin/service-catalog", headers=auth_headers(admin)).json()}
    assert listing["physiotherapist"]["bookable"] is False and listing["physiotherapist"]["priced"] is False


# --- approval per granted role ---------------------------------------------------------------------------------------------


def test_a_carer_is_approved_with_no_licence_by_default(db, client, admin):
    cg = ready(db, "caregiver", doc_role=None)
    r = client.post(f"{BASE}/{cg.id}/approve", headers=auth_headers(admin))
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("role", ["doctor", "physiotherapist", "nutritionist", "nurse"])
def test_a_licensed_role_needs_its_own_verified_licence(db, client, admin, role):
    cg = ready(db, role, doc_role=None)
    r = client.post(f"{BASE}/{cg.id}/approve", headers=auth_headers(admin))
    assert r.status_code == 409
    (code, message), = unmet(r)
    assert code == "LICENSE_NOT_VERIFIED" and "practising licence" in message


def test_a_licence_for_another_role_does_not_count(db, client, admin):
    cg = ready(db, "physiotherapist", doc_role="nurse")
    r = client.post(f"{BASE}/{cg.id}/approve", headers=auth_headers(admin))
    assert r.status_code == 409 and unmet(r)[0][0] == "LICENSE_NOT_VERIFIED"
    assert "Physiotherapy practising licence" in unmet(r)[0][1]


def test_a_legacy_licence_with_no_role_counts_for_every_role(db, client, admin):
    cg = ready(db, "doctor", doc_role="none")
    assert client.post(f"{BASE}/{cg.id}/approve", headers=auth_headers(admin)).status_code == 200


def test_the_owner_can_make_a_carer_licence_required_and_rename_it(db, client, admin):
    r = client.put(f"{ROLES}/caregiver", headers=auth_headers(admin),
                   json={"licence_required": True, "licence_label": "Care certificate", "reason": "owner decision"})
    assert r.status_code == 200 and r.json() == {
        "service_type": "caregiver", "label": "Caregiver", "licence_required": True, "licence_label": "Care certificate"}
    cg = ready(db, "caregiver", doc_role=None)
    resp = client.post(f"{BASE}/{cg.id}/approve", headers=auth_headers(admin))
    assert resp.status_code == 409 and "Care certificate must be verified" in unmet(resp)[0][1]
    listing = client.get(ROLES, headers=auth_headers(admin)).json()
    assert [x["service_type"] for x in listing] == ["nurse", "doctor", "physiotherapist", "caregiver", "nutritionist"]


def test_changing_a_role_rule_is_audited_once_and_is_idempotent(db, client, admin):
    body = {"licence_required": False, "licence_label": "Reference letter"}
    for _ in range(2):
        assert client.put(f"{ROLES}/doctor", headers=auth_headers(admin), json=body).status_code == 200
    rows = db.query(AdminAuditLog).filter_by(action="provider_role.update").all()
    assert len(rows) == 1 and rows[0].entity_id == "doctor" and rows[0].after["licence_required"] is False


def test_role_rules_need_a_known_role_and_a_non_blank_label(db, client, admin):
    h = auth_headers(admin)
    assert client.put(f"{ROLES}/wizard", headers=h, json={"licence_required": True, "licence_label": "x"}).status_code == 404
    assert client.put(f"{ROLES}/doctor", headers=h, json={"licence_required": True, "licence_label": "  "}).status_code == 422


def test_a_rejected_licence_suspends_an_approved_specialist(db, client, admin):
    cg = ready(db, "physiotherapist")
    assert client.post(f"{BASE}/{cg.id}/approve", headers=auth_headers(admin)).status_code == 200
    doc = db.query(CaregiverDocument).filter_by(caregiver_id=cg.id).one()
    r = client.post(f"{BASE}/documents/{doc.id}/decision", headers=auth_headers(admin),
                    json={"decision": "rejected", "reason": "Unreadable"})
    assert r.status_code == 200 and r.json()["auto_suspended"] is True


def test_granting_a_licensed_role_to_an_approved_provider_needs_its_licence(db, client, admin):
    cg = ready(db, "nurse")
    assert client.post(f"{BASE}/{cg.id}/approve", headers=auth_headers(admin)).status_code == 200
    url = f"{BASE}/{cg.id}/skills"
    r = client.put(url, headers=auth_headers(admin), json={"skills": [{"service_type": "nurse"}, {"service_type": "doctor"}]})
    # the nurse licence has no role set by the factory above? it has (nurse): so a doctor grant is refused
    assert r.status_code == 422 and "Medical practising licence" in r.json()["detail"]
    ok = client.put(url, headers=auth_headers(admin), json={"skills": [{"service_type": "nurse"}, {"service_type": "caregiver"}]})
    assert ok.status_code == 200  # a carer needs no licence


# --- the admin's view -----------------------------------------------------------------------------------------------------


def test_the_application_detail_has_a_licence_checklist_per_role(db, client, admin):
    cg = ready(db, "physiotherapist", applying=["physiotherapist", "caregiver", "doctor"])
    body = client.get(f"{BASE}/{cg.id}", headers=auth_headers(admin)).json()
    by_role = {i["service_type"]: i for i in body["licence_checklist"]}
    assert list(by_role) == ["doctor", "physiotherapist", "caregiver"]
    assert by_role["physiotherapist"] == {
        "service_type": "physiotherapist", "label": "Physiotherapist", "granted": True, "licence_required": True,
        "licence_label": "Physiotherapy practising licence", "status": "verified",
        "document_ids": by_role["physiotherapist"]["document_ids"]}
    assert by_role["doctor"]["status"] == "missing" and by_role["doctor"]["granted"] is False
    assert by_role["caregiver"]["status"] == "not_required"
    assert body["documents"][0]["service_type"] == "physiotherapist"


def test_the_list_filters_by_requested_role_and_by_granted_skill(db, client, admin):
    physio = ready(db, "physiotherapist", applying=["physiotherapist"])
    carer = ready(db, "caregiver", applying=["caregiver", "nutritionist"])
    h = auth_headers(admin)

    def ids(**params):
        r = client.get(BASE, params={"profile_status": "under_review", **params}, headers=h)
        assert r.status_code == 200, r.text
        return {i["id"] for i in r.json()["items"]}

    assert ids(requested_role="physiotherapist") == {str(physio.id)}
    assert ids(requested_role="nutritionist") == {str(carer.id)}
    assert ids(skill="caregiver") == {str(carer.id)}
    assert ids(skill="doctor") == set()
    item = client.get(BASE, params={"profile_status": "under_review", "skill": "physiotherapist"}, headers=h).json()["items"][0]
    assert item["skills"] == ["physiotherapist"] and item["requested_skills"] == ["physiotherapist"]
    assert client.get(BASE, params={"skill": "wizard"}, headers=h).status_code == 422


def test_specialties_counts_approved_providers_and_applications(db, client, admin):
    done = ready(db, "physiotherapist", applying=["physiotherapist"])
    assert client.post(f"{BASE}/{done.id}/approve", headers=auth_headers(admin)).status_code == 200
    ready(db, "physiotherapist", applying=["physiotherapist"])  # a second one still under review
    body = client.get(f"{BASE}/specialties", headers=auth_headers(admin)).json()
    by_role = {s["service_type"]: s for s in body["specialties"]}
    assert [s["service_type"] for s in body["specialties"]] == ["nurse", "doctor", "physiotherapist", "caregiver", "nutritionist"]
    assert by_role["physiotherapist"] == {"service_type": "physiotherapist", "label": "Physiotherapist", "approved": 1,
                                         "available_now": 0, "applications": 1}
    assert by_role["nutritionist"]["label"] == "Nutritionist / Dietitian"


# --- the caregiver ------------------------------------------------------------------------------------------------------


def _upload(client, user, **form):
    return client.post(UPLOAD, headers=auth_headers(user), data={"document_type": "license", **form},
                       files={"file": ("licence.pdf", io.BytesIO(b"%PDF-1.4 test"), "application/pdf")})


def test_a_licence_upload_keeps_its_role_issuing_body_and_number(db, client):
    cg = make_caregiver(db, approved=False)
    r = _upload(client, cg.user, service_type="physiotherapist", issuing_body="Some Council", reference_number="PL-0001")
    assert r.status_code == 200, r.text
    assert (r.json()["service_type"], r.json()["issuing_body"], r.json()["reference_number"]) == (
        "physiotherapist", "Some Council", "PL-0001")


def test_an_upload_naming_an_unknown_role_is_refused(db, client):
    cg = make_caregiver(db, approved=False)
    assert _upload(client, cg.user, service_type="wizard").status_code == 422


def test_an_older_app_upload_takes_the_one_role_the_caregiver_applies_as(db, client):
    one = make_caregiver(db, approved=False, applying_as=["doctor"])
    assert _upload(client, one.user).json()["service_type"] == "doctor"
    two = make_caregiver(db, approved=False, applying_as=["doctor", "nurse"])
    assert _upload(client, two.user).json()["service_type"] is None


def test_my_documents_lists_uploads_and_the_licence_asked_per_requested_role(db, client):
    cg = make_caregiver(db, approved=False, applying_as=["physiotherapist", "caregiver"])
    _upload(client, cg.user, service_type="physiotherapist", issuing_body="Some Council")
    r = client.get(DOCS, headers=auth_headers(cg.user))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["documents"][0]["service_type"] == "physiotherapist" and body["documents"][0]["verification_status"] == "pending"
    assert body["requirements"] == [
        {"service_type": "physiotherapist", "label": "Physiotherapist", "licence_required": True,
         "licence_label": "Physiotherapy practising licence", "status": "pending"},
        {"service_type": "caregiver", "label": "Caregiver", "licence_required": False,
         "licence_label": "Care certificate or reference (optional)", "status": "not_required"}]


def test_my_documents_is_for_caregivers_only(db, client):
    assert client.get(DOCS, headers=auth_headers(make_patient(db).user)).status_code == 403


def test_form_options_roles_carry_the_licence_wording(client):
    roles = {r["value"]: r for r in client.get("/api/v1/caregiver/form-options").json()["roles"]}
    assert roles["nutritionist"]["label"] == "Nutritionist / Dietitian"
    assert roles["doctor"] == {"value": "doctor", "label": "Doctor", "licence_required": True,
                               "licence_label": "Medical practising licence", "issuing_body_label": "Issuing body",
                               "reference_number_label": "Licence number"}
    assert roles["caregiver"]["licence_required"] is False


def test_home_names_the_granted_roles(db, client):
    cg = make_caregiver(db)
    db.add_all([CaregiverSkill(caregiver_id=cg.id, service_type="physiotherapist"),
                CaregiverSkill(caregiver_id=cg.id, service_type="nutritionist")])
    db.commit()
    body = client.get("/api/v1/caregiver/home", headers=auth_headers(cg.user)).json()
    assert body["roles"] == [{"service_type": "physiotherapist", "label": "Physiotherapist"},
                             {"service_type": "nutritionist", "label": "Nutritionist / Dietitian"}]


# --- a specialist's visit documentation under the append-only rule ---------------------------------------------------------


def test_a_physiotherapist_documents_a_visit_append_only(db, client):
    """Visit documentation is for any caregiver on the visit, whatever the role; an entry is final, a follow-up is a new entry."""
    from app.tests.care_plan_helpers import BASE as CP, h, self_visit

    cg = make_caregiver(db)
    db.add(CaregiverSkill(caregiver_id=cg.id, service_type="physiotherapist"))
    db.commit()
    _, booking = self_visit(db, cg, service_type="physiotherapist")
    url = f"{CP}/bookings/{booking.id}/documentation"
    saved = client.post(url, json={"body": "Placeholder: gait exercises done"}, headers=h(cg))
    assert saved.status_code == 201, saved.text
    final = client.put(f"{url}/{saved.json()['id']}", json={"body": "changed"}, headers=h(cg))
    assert final.status_code == 409 and final.json()["detail"]["code"] == "entry_is_final"
    follow = client.post(url, json={"body": "Placeholder: follow-up", "addendum_to_id": saved.json()["id"]}, headers=h(cg))
    assert follow.status_code == 201
