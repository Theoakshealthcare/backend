"""Finance decides a held payout account: the caregiver is told once (push and e-mail, plain words, never the other name), and the
wallet summary says the account is held and how much is waiting because of it."""

import pytest

from app.db.models.caregiver import CaregiverBankAccount, CaregiverWallet
from app.db.models.push_token import PushToken
from app.services import bank_accounts, bank_notify
from app.tests.factories import auth_headers, make_admin, make_caregiver
from app.tests.fakes import expo  # noqa: F401  (fixture)

ACCOUNT = "/api/v1/caregiver/bank-account"
WALLET = "/api/v1/caregiver/wallet"
REVIEWS = "/api/v1/admin/payouts/bank-reviews"
OTHER_NAME = "CHIDI OBI"


@pytest.fixture(autouse=True)
def _fresh_state(fake_paystack):
    bank_accounts.clear_bank_cache()
    bank_accounts.clear_throttle()
    yield
    bank_accounts.clear_bank_cache()
    bank_accounts.clear_throttle()


@pytest.fixture
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(bank_notify.email_service, "send_email", lambda to, subject, html: sent.append((to, subject, html)) or True)
    return sent


def _flagged(db, client, fake_paystack, *, balance=1_000_000, number="0123456789"):
    cg = make_caregiver(db, full_name="Ada Okafor")
    db.add(CaregiverWallet(caregiver_id=cg.id, balance=balance))
    db.add(PushToken(user_id=cg.user_id, token="ExponentPushToken[bank-decision-test]", platform="ios"))
    db.commit()
    fake_paystack.accounts[(number, "058")] = OTHER_NAME
    r = client.put(ACCOUNT, json={"account_number": number, "bank_code": "058"}, headers=auth_headers(cg.user))
    assert r.status_code == 200 and r.json()["name_review_status"] == "pending", r.text
    return cg


def _decide(db, client, cg, verb):
    db.expire_all()
    token = bank_accounts.account_review_token(db.query(CaregiverBankAccount).filter_by(caregiver_id=cg.id).one())
    admin = auth_headers(make_admin(db, ["finance"], password=None))
    return client.post(f"{REVIEWS}/{cg.id}/{verb}", json={"reason": "Checked: Chidi is her husband", "review_token": token}, headers=admin)


@pytest.mark.parametrize("verb,kind", [("approve", "approved"), ("reject", "rejected")])
def test_a_decision_pushes_and_emails_the_caregiver_without_the_other_name(db, client, fake_paystack, expo, mails, verb, kind):
    cg = _flagged(db, client, fake_paystack)
    assert _decide(db, client, cg, verb).status_code == 200
    heading, message = bank_notify.COPY[kind]
    assert [(m["title"], m["body"], m["data"]) for m in expo.messages] == [(heading, message, {"type": f"bank_account_{kind}"})]
    assert len(mails) == 1 and mails[0][0] == cg.email and heading in mails[0][1]
    everything = expo.raw_bodies + mails[0][2] + heading + message
    for leak in (OTHER_NAME, "Chidi", "CHIDI", "husband", "0123456789"):
        assert leak not in everything


def test_a_rejection_says_what_to_do_next(db, client, fake_paystack, expo, mails):
    cg = _flagged(db, client, fake_paystack)
    _decide(db, client, cg, "reject")
    body = expo.messages[0]["body"]
    assert "own name" in body and "contact support" in body


def test_a_second_decision_does_not_notify_again(db, client, fake_paystack, expo, mails):
    cg = _flagged(db, client, fake_paystack)
    assert _decide(db, client, cg, "approve").status_code == 200
    assert _decide(db, client, cg, "approve").status_code == 409
    assert _decide(db, client, cg, "reject").status_code == 409
    assert len(expo.messages) == 1 and len(mails) == 1


def test_a_refused_decision_notifies_nobody(db, client, fake_paystack, expo, mails):
    cg = _flagged(db, client, fake_paystack)
    admin = auth_headers(make_admin(db, ["finance"], password=None))
    r = client.post(f"{REVIEWS}/{cg.id}/approve", json={"reason": "x", "review_token": "0" * 32}, headers=admin)
    assert r.status_code == 409
    assert expo.messages == [] and mails == []


def test_a_failing_push_or_email_never_fails_the_decision(db, client, fake_paystack, monkeypatch):
    cg = _flagged(db, client, fake_paystack)

    def boom(*a, **k):
        raise OSError("down")

    monkeypatch.setattr(bank_notify.push_service, "get_push_service", boom)
    monkeypatch.setattr(bank_notify.email_service, "send_email", boom)
    assert _decide(db, client, cg, "approve").status_code == 200
    db.expire_all()
    assert db.query(CaregiverBankAccount).filter_by(caregiver_id=cg.id).one().name_review_status == "approved"


def test_a_failure_while_looking_up_the_caregiver_never_fails_the_decision(db, client, fake_paystack, monkeypatch):
    cg = _flagged(db, client, fake_paystack)
    monkeypatch.setattr(bank_notify, "deliver", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert _decide(db, client, cg, "reject").status_code == 200


# --- the wallet summary ------------------------------------------------------------------------------------------------


def _wallet(client, cg):
    r = client.get(WALLET, headers=auth_headers(cg.user))
    assert r.status_code == 200, r.text
    return r.json()


def test_the_wallet_says_the_account_is_under_review_and_how_much_waits(db, client, fake_paystack):
    cg = _flagged(db, client, fake_paystack, balance=1_250_000)
    w = _wallet(client, cg)
    assert w["payout_account_hold"] == "pending" and w["payout_held_kobo"] == 1_250_000 == w["available_balance"]


def test_the_wallet_says_the_account_was_not_accepted_after_a_rejection(db, client, fake_paystack, expo, mails):
    cg = _flagged(db, client, fake_paystack, balance=500_000)
    _decide(db, client, cg, "reject")
    w = _wallet(client, cg)
    assert w["payout_account_hold"] == "rejected" and w["payout_held_kobo"] == 500_000


def test_the_hold_clears_on_approval_and_never_shows_for_a_matching_account_or_no_account(db, client, fake_paystack, expo, mails):
    cg = _flagged(db, client, fake_paystack)
    _decide(db, client, cg, "approve")
    assert _wallet(client, cg)["payout_account_hold"] is None and _wallet(client, cg)["payout_held_kobo"] == 0
    ok = make_caregiver(db, full_name="Ada Okafor")
    db.add(CaregiverWallet(caregiver_id=ok.id, balance=700_000))
    db.commit()
    fake_paystack.accounts[("2222222222", "058")] = "ADA OKAFOR"
    client.put(ACCOUNT, json={"account_number": "2222222222", "bank_code": "058"}, headers=auth_headers(ok.user))
    assert _wallet(client, ok)["payout_account_hold"] is None and _wallet(client, ok)["payout_held_kobo"] == 0
    bare = make_caregiver(db)
    assert _wallet(client, bare)["payout_account_hold"] is None


def test_the_held_amount_is_net_of_a_refund_debt(db, client, fake_paystack):
    cg = _flagged(db, client, fake_paystack, balance=1_000_000)
    db.query(CaregiverWallet).filter_by(caregiver_id=cg.id).update({"owed_kobo": 300_000})
    db.commit()
    w = _wallet(client, cg)
    assert w["available_balance"] == 1_000_000 and w["payout_held_kobo"] == 700_000
    db.query(CaregiverWallet).filter_by(caregiver_id=cg.id).update({"owed_kobo": 2_000_000})
    db.commit()
    assert _wallet(client, cg)["payout_held_kobo"] == 0
