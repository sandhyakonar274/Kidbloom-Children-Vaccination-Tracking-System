import sys
import os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
import re
import time
import hashlib
import pytest
from datetime import datetime, date, timedelta
from unittest.mock import patch, MagicMock

from app import create_app
from models import (
    db, Parent, Doctor, Hospital, Vaccine, Child, VaccinationRecord,
    RescheduleRequest, Notification, SmsDelivery, RescheduleSlotSeat
)
from services.sms_service import normalize_phone_number, dispatch_sms
from services.email_service import send_email_otp


@pytest.fixture
def app():
    app = create_app({
        'TESTING': True,
        'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:',
        'WTF_CSRF_ENABLED': False,
        'SECRET_KEY': 'test-secret-key-123',
        'SMS_MODE': 'SIMULATED',
        'SMS_API_KEY': '',
        'MAIL_MODE': 'LIVE',
        'SMTP_HOST': 'smtp.example.com',
        'SMTP_USERNAME': 'test@example.com',
        'SMTP_PASSWORD': 'password',
        'MAIL_DEFAULT_SENDER': 'test@example.com',
        'OTP_EXPIRY_SECONDS': 300,
        'OTP_RESEND_COOLDOWN_SECONDS': 60,
        'OTP_MAX_ATTEMPTS': 5
    })

    with app.app_context():
        # Hospital and vaccines are seeded by create_app(). Seed doctor if not present.
        doc = Doctor.query.get(1)
        if not doc:
            doc = Doctor(
                id=1,
                name="Dr. Test",
                hospital_name="NMMC Urban Health Post (UHP) Sector 15 Nerul",
                hospital_id=1,
                registration_id="MCI-TEST-001",
                email="doctor@test.com",
                phone="9822011223",
                is_active=True
            )
            doc.set_password("doctor123")
            db.session.add(doc)
            db.session.commit()

        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


# =====================================================================
# 1. OTP TESTS
# =====================================================================

def test_email_otp_send_and_verify_success(client):
    """Verify that a generated email OTP correctly verifies via /api/verify-otp."""
    with patch('routes.auth.send_email_otp', return_value=(True, 'Email sent')):
        resp = client.post('/api/send-otp', json={'recipient': 'parent@example.com', 'type': 'email'})
        assert resp.status_code == 200
        assert resp.get_json()['status'] == 'success'

    # Extract stored hash from session and deduce that a matching 6-digit input succeeds
    with client.session_transaction() as sess:
        saved_hash = sess.get('otp_email_parent@example.com')
        assert saved_hash is not None
        assert len(saved_hash) == 64

    # We test verifying with correct OTP by setting a known OTP in session
    known_otp = '123456'
    known_hash = hashlib.sha256(known_otp.encode('utf-8')).hexdigest()
    with client.session_transaction() as sess:
        sess['otp_email_parent@example.com'] = known_hash
        sess['otp_expiry_email_parent@example.com'] = int(time.time()) + 300
        sess['otp_attempts_email_parent@example.com'] = 0

    verify_resp = client.post('/api/verify-otp', json={
        'recipient': 'parent@example.com',
        'otp': '123456',
        'type': 'email'
    })
    assert verify_resp.status_code == 200
    assert verify_resp.get_json()['status'] == 'success'

    # Verify session has verified_email and OTP was consumed
    with client.session_transaction() as sess:
        assert sess.get('verified_email') == 'parent@example.com'
        assert sess.get('otp_email_parent@example.com') is None


def test_incorrect_otp_fails(client):
    """Incorrect OTP is rejected and increments attempt count."""
    known_otp = '654321'
    known_hash = hashlib.sha256(known_otp.encode('utf-8')).hexdigest()
    with client.session_transaction() as sess:
        sess['otp_email_parent@example.com'] = known_hash
        sess['otp_expiry_email_parent@example.com'] = int(time.time()) + 300
        sess['otp_attempts_email_parent@example.com'] = 0

    verify_resp = client.post('/api/verify-otp', json={
        'recipient': 'parent@example.com',
        'otp': '000000',
        'type': 'email'
    })
    assert verify_resp.status_code == 400
    assert 'Incorrect OTP' in verify_resp.get_json()['message']

    with client.session_transaction() as sess:
        assert sess.get('otp_attempts_email_parent@example.com') == 1


def test_expired_otp_fails(client):
    """Expired OTP is rejected and purged."""
    known_hash = hashlib.sha256('123456'.encode('utf-8')).hexdigest()
    with client.session_transaction() as sess:
        sess['otp_email_parent@example.com'] = known_hash
        sess['otp_expiry_email_parent@example.com'] = int(time.time()) - 10  # Expired 10s ago

    verify_resp = client.post('/api/verify-otp', json={
        'recipient': 'parent@example.com',
        'otp': '123456',
        'type': 'email'
    })
    assert verify_resp.status_code == 400
    assert 'expired' in verify_resp.get_json()['message'].lower()


def test_leading_zero_and_whitespace_handled(client):
    """Leading-zero OTPs (e.g. '012345') and whitespace are handled correctly."""
    leading_zero_otp = '012345'
    known_hash = hashlib.sha256(leading_zero_otp.encode('utf-8')).hexdigest()
    with client.session_transaction() as sess:
        sess['otp_email_parent@example.com'] = known_hash
        sess['otp_expiry_email_parent@example.com'] = int(time.time()) + 300

    # User enters with spaces
    verify_resp = client.post('/api/verify-otp', json={
        'recipient': 'parent@example.com',
        'otp': ' 012 345 ',
        'type': 'email'
    })
    assert verify_resp.status_code == 200
    assert verify_resp.get_json()['status'] == 'success'


def test_otp_cannot_be_reused_after_consumption(client):
    """Once verified, an OTP cannot be reused."""
    known_hash = hashlib.sha256('123456'.encode('utf-8')).hexdigest()
    with client.session_transaction() as sess:
        sess['otp_email_parent@example.com'] = known_hash
        sess['otp_expiry_email_parent@example.com'] = int(time.time()) + 300

    # First verify succeeds
    r1 = client.post('/api/verify-otp', json={'recipient': 'parent@example.com', 'otp': '123456', 'type': 'email'})
    assert r1.status_code == 200

    # Second verify with same OTP must fail
    r2 = client.post('/api/verify-otp', json={'recipient': 'parent@example.com', 'otp': '123456', 'type': 'email'})
    assert r2.status_code == 400


def test_otp_cross_account_isolation(client):
    """An OTP sent to user A cannot verify user B."""
    known_hash = hashlib.sha256('123456'.encode('utf-8')).hexdigest()
    with client.session_transaction() as sess:
        sess['otp_email_user_a@example.com'] = known_hash
        sess['otp_expiry_email_user_a@example.com'] = int(time.time()) + 300

    # User B attempts to verify with the same OTP
    r = client.post('/api/verify-otp', json={'recipient': 'user_b@example.com', 'otp': '123456', 'type': 'email'})
    assert r.status_code == 400


def test_resend_invalidates_previous_otp(client):
    """Resending an OTP replaces the stored hash and invalidates the older one."""
    with patch('routes.auth.send_email_otp', return_value=(True, 'Email sent')):
        # Send 1
        client.post('/api/send-otp', json={'recipient': 'resend@example.com', 'type': 'email'})
        with client.session_transaction() as sess:
            first_hash = sess.get('otp_email_resend@example.com')

        # Send 2 (resend)
        client.post('/api/send-otp', json={'recipient': 'resend@example.com', 'type': 'email'})
        with client.session_transaction() as sess:
            second_hash = sess.get('otp_email_resend@example.com')

        assert first_hash is not None
        assert second_hash is not None
        # Probabilistically, two random 6-digit numbers differ
        assert first_hash != second_hash


def test_registration_flow_clears_verification_state(client, app):
    """Successful registration registers parent and consumes verified session keys."""
    with client.session_transaction() as sess:
        sess['verified_email'] = 'newparent@example.com'
        sess['verified_phone'] = '+919876543210'

    resp = client.post('/register', data={
        'name': 'New Parent',
        'email': 'newparent@example.com',
        'phone': '9876543210',
        'password': 'password123',
        'confirm_password': 'password123',
        'village': 'Nerul',
        'district': 'Navi Mumbai',
        'state': 'Maharashtra',
        'pincode': '400706'
    }, follow_redirects=True)
    assert resp.status_code == 200

    with app.app_context():
        p = Parent.query.filter_by(email='newparent@example.com').first()
        assert p is not None
        assert p.name == 'New Parent'

    # Verified flags must have been popped
    with client.session_transaction() as sess:
        assert sess.get('verified_email') is None
        assert sess.get('verified_phone') is None


# =====================================================================
# 2. SMS TESTS
# =====================================================================

def test_phone_number_normalization():
    """Verify phone normalization for 10-digit, +91, and invalid numbers."""
    normalized, err = normalize_phone_number('9876543210')
    assert normalized == '+919876543210'
    assert err is None

    normalized, err = normalize_phone_number('+919876543210')
    assert normalized == '+919876543210'
    assert err is None

    normalized, err = normalize_phone_number('12345')
    assert normalized is None
    assert err is not None


def test_sms_simulated_mode(app):
    """In SIMULATED mode, dispatch_sms logs and records delivery as Simulated."""
    with app.app_context():
        app.config['SMS_MODE'] = 'SIMULATED'
        ok, detail = dispatch_sms('9876543210', 'Simulated message', notification_type='Test')
        assert ok is True
        assert 'Simulated' in detail

        rec = SmsDelivery.query.filter_by(phone_number='+919876543210').order_by(SmsDelivery.id.desc()).first()
        assert rec is not None
        assert rec.status == 'Simulated'


def test_sms_live_mode_missing_api_key(app):
    """In LIVE mode without SMS_API_KEY, delivery fails clearly."""
    with app.app_context():
        app.config['SMS_MODE'] = 'LIVE'
        app.config['SMS_API_KEY'] = ''
        ok, detail = dispatch_sms('9876543210', 'Test message', notification_type='Test')
        assert ok is False
        assert 'SMS_API_KEY is not configured' in detail


def test_sms_live_mode_payload_omits_sender_id_on_route_q(app):
    """On route 'q', Fast2SMS payload must not include sender_id."""
    with app.app_context():
        app.config['SMS_MODE'] = 'LIVE'
        app.config['SMS_API_KEY'] = 'fake-api-key'
        app.config['SMS_ROUTE'] = 'q'
        app.config['SMS_SENDER_ID'] = 'KIDBLM'

        with patch('requests.post') as mock_post:
            mock_resp = MagicMock()
            mock_resp.ok = True
            mock_resp.text = '{"return": true, "message": "Message sent successfully"}'
            mock_resp.json.return_value = {'return': True, 'message': 'Message sent successfully'}
            mock_post.return_value = mock_resp

            ok, detail = dispatch_sms('9876543210', 'Live message', notification_type='Test')
            assert ok is True
            payload = mock_post.call_args[1].get('json')
            assert 'sender_id' not in payload
            assert payload['route'] == 'q'
            assert payload['numbers'] == '9876543210'


# =====================================================================
# 3. DOCTOR RESCHEDULE APPROVAL & RETRY TESTS
# =====================================================================

@pytest.fixture
def reschedule_setup(app):
    with app.app_context():
        p = Parent(
            id=10,
            name="Ravi Kumar",
            email="ravi@example.com",
            phone="9876543210",
            village="Nerul",
            district="Navi Mumbai"
        )
        p.set_password("pass123")
        db.session.add(p)
        db.session.commit()

        c = Child(
            id=10,
            parent_id=10,
            name="Ananya",
            dob=date.today() - timedelta(days=60),
            gender="Female",
            blood_group="B+",
            birth_weight=3.1,
            birth_height=49.0,
            birth_hospital="Test Health Post"
        )
        db.session.add(c)
        db.session.commit()

        vr = VaccinationRecord(
            id=10,
            child_id=10,
            vaccine_id=1,
            due_date=date.today() - timedelta(days=5),
            status="Missed"
        )
        db.session.add(vr)
        db.session.commit()

        pref_date = date.today() + timedelta(days=10)
        req = RescheduleRequest(
            id=10,
            record_id=10,
            child_id=10,
            parent_id=10,
            hospital_id=1,
            reason="Child had mild fever",
            preferred_date=pref_date,
            preferred_time="Morning (9:00 AM - 12:00 PM)",
            status="Pending"
        )
        db.session.add(req)
        seat = RescheduleSlotSeat(
            request_id=10,
            hospital_id=1,
            preferred_date=pref_date,
            preferred_time="Morning (9:00 AM - 12:00 PM)",
            seat_number=1
        )
        db.session.add(seat)
        db.session.commit()
    return {'parent_id': 10, 'child_id': 10, 'record_id': 10, 'request_id': 10, 'pref_date': pref_date}


def test_doctor_approve_reschedule_persists_and_attempts_notification(client, app, reschedule_setup):
    """Doctor approving reschedule persists status and triggers SMS notification."""
    pref_date = reschedule_setup['pref_date']
    # Login as doctor
    login_resp = client.post('/doctor/login', data={'email': 'doctor@test.com', 'password': 'doctor123'}, follow_redirects=True)
    assert login_resp.status_code == 200

    # Doctor approves
    with patch('services.sms_service.dispatch_sms') as mock_sms:
        mock_sms.return_value = (True, 'SMS sent')
        app.config['SMS_MODE'] = 'LIVE'
        resp = client.post('/doctor/approve-reschedule/10', data={'doctor_remarks': 'Approved, visit clinic.'}, follow_redirects=True)
        assert resp.status_code == 200

        # Verify DB state
        with app.app_context():
            req_db = db.session.get(RescheduleRequest, 10)
            assert req_db.status == 'Approved'
            assert req_db.doctor_id == 1

            vr_db = db.session.get(VaccinationRecord, 10)
            assert vr_db.status == 'Upcoming'
            assert vr_db.due_date == pref_date

            # In-app notification created
            notif = Notification.query.filter_by(parent_id=10).first()
            assert notif is not None
            assert 'Approved' in notif.title

        # Verify SMS dispatch attempted to the correct parent phone
        assert mock_sms.called
        call_phone = mock_sms.call_args[0][0]
        assert call_phone == '9876543210'


def test_doctor_cannot_approve_already_processed_request(client, app, reschedule_setup):
    """A request that is already Approved cannot be approved again."""
    client.post('/doctor/login', data={'email': 'doctor@test.com', 'password': 'doctor123'}, follow_redirects=True)

    with app.app_context():
        req = db.session.get(RescheduleRequest, 10)
        req.status = 'Approved'
        db.session.commit()

    with patch('services.sms_service.dispatch_sms') as mock_sms:
        resp = client.post('/doctor/approve-reschedule/10', follow_redirects=True)
        assert resp.status_code == 200
        # No duplicate SMS should be sent
        assert not mock_sms.called


def test_retry_reschedule_notification(client, app, reschedule_setup):
    """Doctor can retry notification on an approved request without changing status."""
    client.post('/doctor/login', data={'email': 'doctor@test.com', 'password': 'doctor123'}, follow_redirects=True)

    with app.app_context():
        req = db.session.get(RescheduleRequest, 10)
        req.status = 'Approved'
        db.session.commit()

    with patch('services.sms_service.dispatch_sms') as mock_sms:
        mock_sms.return_value = (True, 'SMS sent')
        app.config['SMS_MODE'] = 'LIVE'
        resp = client.post('/doctor/retry-reschedule-notification/10', follow_redirects=True)
        assert resp.status_code == 200
        assert mock_sms.called
        assert mock_sms.call_args[0][0] == '9876543210'

        with app.app_context():
            req = db.session.get(RescheduleRequest, 10)
            assert req.status == 'Approved'  # Unchanged
