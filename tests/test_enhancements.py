import io
import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app import create_app
from models import (
    db, Admin, Parent, Doctor, Hospital, Vaccine, Child,
    VaccinationRecord, HospitalInventory, QRCodeCard, AuditLog, PilotInquiry
)
from utils import (
    generate_qr_card, generate_pdf_vaccination_report,
    compute_child_immunization_score, generate_vaccination_schedule
)


class KidBloomEnhancementsTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.app = create_app({
            'TESTING': True,
            'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:',
            'WTF_CSRF_ENABLED': False,
            'SECRET_KEY': 'test-enhancement-secret',
            'SMS_MODE': 'SIMULATED',
            'MAIL_MODE': 'LIVE',
            'SMTP_HOST': 'smtp.example.com',
            'SMTP_USERNAME': 'test@example.com',
            'SMTP_PASSWORD': 'password',
            'MAIL_DEFAULT_SENDER': 'test@example.com',
            'UPLOAD_FOLDER': os.path.join(self.tmpdir.name, 'uploads'),
            'QR_FOLDER': os.path.join(self.tmpdir.name, 'qr_codes'),
            'PDF_FOLDER': os.path.join(self.tmpdir.name, 'pdf_reports'),
        })
        self.client = self.app.test_client()

        with self.app.app_context():
            admin = Admin(name="Test Admin", email="testadmin@example.com")
            admin.set_password("StrongTestAdmin123")
            db.session.add(admin)

            hosp = Hospital(
                name="Test Verified Clinic",
                hospital_type="Government",
                location="Sector 15",
                village="Nerul",
                city="Navi Mumbai",
                district="Navi Mumbai",
                pincode="400706",
                contact_number="+919822000001",
                verification_status="Verified",
                subscription_plan="None",
                subscription_status="Inactive"
            )
            db.session.add(hosp)
            db.session.flush()
            self.hospital_id = hosp.id

            doc = Doctor(
                name="Dr. Priya Deshmukh",
                email="doctor@clinic.test",
                phone="+919822011223",
                registration_id="MCI-2026-1001",
                hospital_name=hosp.name,
                hospital_id=hosp.id,
                hospital_location="Sector 15, Nerul",
                specialization="Pediatrician",
                hospital_approval_status="Approved",
                is_active=True
            )
            doc.set_password("DoctorPass123")
            db.session.add(doc)

            parent1 = Parent(
                name="Sunita Patil",
                email="sunita@example.com",
                phone="+919876543210",
                village="Nerul",
                district="Navi Mumbai",
                state="Maharashtra",
                pincode="400706",
                is_verified=True,
                consent_accepted=True
            )
            parent1.set_password("ParentPass123")
            db.session.add(parent1)

            parent2 = Parent(
                name="Other Parent",
                email="other@example.com",
                phone="+919811111111",
                village="Panvel",
                district="Raigad",
                state="Maharashtra",
                pincode="410206",
                is_verified=True,
                consent_accepted=True
            )
            parent2.set_password("OtherPass123")
            db.session.add(parent2)
            db.session.commit()

            self.doctor_id = doc.id
            self.parent1_id = parent1.id
            self.parent2_id = parent2.id

            child = Child(
                parent_id=parent1.id,
                name="Aarav Patil",
                dob=date.today() - timedelta(days=60),
                gender="Male",
                blood_group="O+",
                birth_weight=3.2,
                birth_height=50.0,
                birth_hospital="NMMC UHP Nerul"
            )
            db.session.add(child)
            db.session.commit()
            generate_vaccination_schedule(child)
            generate_qr_card(child, self.app.config['QR_FOLDER'])
            self.child_id = child.id

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
        self.tmpdir.cleanup()

    def test_doctor_self_signup_is_blocked(self):
        """Public /doctor/signup must not create an active doctor account."""
        resp_get = self.client.get('/doctor/signup', follow_redirects=False)
        self.assertEqual(resp_get.status_code, 302)

        resp_post = self.client.post('/doctor/signup', data={
            'name': 'Dr. Rogue',
            'email': 'rogue@example.com',
            'phone': '9999999999',
            'registration_id': 'FAKE-999',
            'hospital_name': 'Fake Clinic',
            'hospital_location': 'Nowhere',
            'specialization': 'Pediatrician',
            'password': 'Password123',
            'confirm_password': 'Password123'
        }, follow_redirects=True)
        self.assertEqual(resp_post.status_code, 200)
        with self.app.app_context():
            self.assertIsNone(Doctor.query.filter_by(email='rogue@example.com').first())

    def test_role_isolation_parent_cannot_access_admin_or_doctor(self):
        self.client.post('/login', data={'email': 'sunita@example.com', 'password': 'ParentPass123'})
        r_admin = self.client.get('/admin/dashboard', follow_redirects=False)
        r_doc = self.client.get('/doctor/dashboard', follow_redirects=False)
        self.assertEqual(r_admin.status_code, 302)
        self.assertEqual(r_doc.status_code, 302)

    def test_forgot_password_requires_otp_verification(self):
        """Unverified POST to /forgot-password must not change the parent's password."""
        resp = self.client.post('/forgot-password', data={
            'email': 'sunita@example.com',
            'new_password': 'HackedPassword123',
            'confirm_password': 'HackedPassword123'
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        with self.app.app_context():
            p = Parent.query.filter_by(email='sunita@example.com').first()
            self.assertTrue(p.check_password('ParentPass123'))
            self.assertFalse(p.check_password('HackedPassword123'))

        # Now run OTP flow with purpose='reset'
        with patch('routes.auth.send_email_otp', return_value=(True, 'OTP sent')):
            r_send = self.client.post('/api/send-otp', json={
                'recipient': 'sunita@example.com',
                'type': 'email',
                'purpose': 'reset'
            })
            self.assertEqual(r_send.status_code, 200)

        import hashlib, time
        with self.client.session_transaction() as sess:
            sess['otp_reset_email_sunita@example.com'] = hashlib.sha256(b'654321').hexdigest()
            sess['otp_expiry_reset_email_sunita@example.com'] = int(time.time()) + 300
            sess['otp_attempts_reset_email_sunita@example.com'] = 0

        r_verify = self.client.post('/api/verify-otp', json={
            'recipient': 'sunita@example.com',
            'otp': '654321',
            'type': 'email',
            'purpose': 'reset'
        })
        self.assertEqual(r_verify.status_code, 200)

        r_reset = self.client.post('/forgot-password', data={
            'email': 'sunita@example.com',
            'new_password': 'NewSecurePass123',
            'confirm_password': 'NewSecurePass123'
        }, follow_redirects=True)
        self.assertEqual(r_reset.status_code, 200)
        with self.app.app_context():
            p = Parent.query.filter_by(email='sunita@example.com').first()
            self.assertTrue(p.check_password('NewSecurePass123'))
            audit = AuditLog.query.filter_by(action='parent_password_reset').first()
            self.assertIsNotNone(audit)

    def test_qr_privacy_and_token_rotation(self):
        """Public QR verification must never leak PII; authorized owner/doctor sees full details; rotation revokes old token."""
        with self.app.app_context():
            card = QRCodeCard.query.filter_by(child_id=self.child_id).first()
            self.assertIsNotNone(card)
            self.assertFalse(card.card_hash.startswith('KB-QR-'))
            token = card.card_hash

        # 1. Public unauthenticated scan must NOT contain child name, parent name, or phone
        r_pub = self.client.get(f'/verify-card/{token}')
        self.assertEqual(r_pub.status_code, 200)
        body_pub = r_pub.get_data(as_text=True)
        self.assertIn(f'KB-{self.child_id:05d}', body_pub)
        self.assertNotIn('Aarav Patil', body_pub)
        self.assertNotIn('Sunita Patil', body_pub)
        self.assertNotIn('9876543210', body_pub)

        # 2. Unrelated parent2 must NOT see child1 PII either
        self.client.post('/login', data={'email': 'other@example.com', 'password': 'OtherPass123'})
        r_other = self.client.get(f'/verify-card/{token}')
        self.assertEqual(r_other.status_code, 200)
        self.assertNotIn('Aarav Patil', r_other.get_data(as_text=True))
        self.client.get('/logout')

        # 3. Owner parent1 CAN see full record and rotate token
        self.client.post('/login', data={'email': 'sunita@example.com', 'password': 'ParentPass123'})
        r_owner = self.client.get(f'/verify-card/{token}')
        self.assertEqual(r_owner.status_code, 200)
        self.assertIn('Aarav Patil', r_owner.get_data(as_text=True))

        r_rot = self.client.post(f'/parent/qr-card/{self.child_id}/regenerate', follow_redirects=True)
        self.assertEqual(r_rot.status_code, 200)

        with self.app.app_context():
            new_token = QRCodeCard.query.filter_by(child_id=self.child_id).first().card_hash
            self.assertNotEqual(token, new_token)

        # Old token now returns 404
        r_old = self.client.get(f'/verify-card/{token}')
        self.assertEqual(r_old.status_code, 404)

    def test_doctor_verify_vaccine_decrements_inventory_and_logs_audit(self):
        with self.app.app_context():
            first_rec = VaccinationRecord.query.filter_by(child_id=self.child_id).order_by(VaccinationRecord.due_date.asc()).first()
            rec_id = first_rec.id
            inv = HospitalInventory(hospital_id=1, vaccine_id=first_rec.vaccine_id, stock_quantity=10)
            db.session.add(inv)
            db.session.commit()
            inv_id = inv.id

        self.client.post('/doctor/login', data={'email': 'doctor@clinic.test', 'password': 'DoctorPass123'})
        resp = self.client.post(f'/doctor/approve-vaccine/{rec_id}', data={
            'given_date': date.today().isoformat(),
            'doctor_notes': 'Batch B-998'
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

        with self.app.app_context():
            rec = db.session.get(VaccinationRecord, rec_id)
            self.assertEqual(rec.status, 'Completed')
            self.assertEqual(rec.doctor_id, self.doctor_id)
            inv = db.session.get(HospitalInventory, inv_id)
            self.assertEqual(inv.stock_quantity, 9)
            audit = AuditLog.query.filter_by(action='vaccine_verified_completed', target_id=rec_id).first()
            self.assertIsNotNone(audit)

    def test_reject_unsafe_file_upload_extensions(self):
        self.client.post('/login', data={'email': 'sunita@example.com', 'password': 'ParentPass123'})
        resp = self.client.post('/parent/add-child', data={
            'name': 'Unsafe Upload Child',
            'dob': (date.today() - timedelta(days=10)).isoformat(),
            'gender': 'Female',
            'blood_group': 'A+',
            'birth_weight': '3.0',
            'birth_height': '49.0',
            'birth_hospital': 'NMMC',
            'photo': (io.BytesIO(b'<script>alert(1)</script>'), 'evil.html')
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertIn('Invalid photo format', resp.get_data(as_text=True))

    def test_dynamic_immunization_score_and_pdf_generation(self):
        with self.app.app_context():
            child = db.session.get(Child, self.child_id)
            records = VaccinationRecord.query.filter_by(child_id=self.child_id).all()
            score_before, _ = compute_child_immunization_score(records)
            self.assertEqual(score_before, 0)  # 60-day-old child has birth & 6w missed initially

            pdf_rel = generate_pdf_vaccination_report(child, self.app.config['PDF_FOLDER'])
            pdf_abs = os.path.join(self.app.config['PDF_FOLDER'], os.path.basename(pdf_rel))
            self.assertTrue(os.path.exists(pdf_abs))
            with open(pdf_abs, 'rb') as f:
                self.assertTrue(f.read(5).startswith(b'%PDF-'))

    def test_admin_backup_audit_logs_and_duplicate_doctor_guard(self):
        self.client.post('/admin/login', data={'email': 'testadmin@example.com', 'password': 'StrongTestAdmin123'})

        # Duplicate registration_id should not crash with 500
        r_dup = self.client.post('/admin/doctor/create', data={
            'name': 'Dr. Duplicate',
            'email': 'unique_doc@clinic.test',
            'phone': '9822099887',
            'registration_id': 'MCI-2026-1001',  # already taken
            'hospital_id': str(self.hospital_id),
            'password': 'Password123'
        }, follow_redirects=True)
        self.assertEqual(r_dup.status_code, 200)
        self.assertIn('already exists', r_dup.get_data(as_text=True))

        # Verify hospital status update (cannot fake Paid status without Razorpay)
        r_ver = self.client.post(f'/admin/hospital/verify/{self.hospital_id}', data={
            'verification_status': 'Verified',
            'verification_notes': 'Documents verified'
        }, follow_redirects=True)
        self.assertEqual(r_ver.status_code, 200)
        with self.app.app_context():
            self.assertEqual(db.session.get(Hospital, self.hospital_id).verification_status, 'Verified')

        # Download sanitized JSON backup (must exclude password_hash)
        r_bak = self.client.get('/admin/backup/download')
        self.assertEqual(r_bak.status_code, 200)
        payload = json.loads(r_bak.get_data(as_text=True))
        self.assertIn('tables', payload)
        for p in payload['tables']['parents']:
            self.assertNotIn('password_hash', p)

        # Audit logs page renders cleanly
        r_aud = self.client.get('/admin/audit-logs')
        self.assertEqual(r_aud.status_code, 200)

    def test_pricing_pilot_inquiry_submission(self):
        resp = self.client.post('/pricing', data={
            'organization_name': 'Sahyadri Child Clinic',
            'organization_type': 'Pediatric Clinic',
            'contact_name': 'Dr. Kulkarni',
            'email': 'kulkarni@sahyadri.in',
            'phone': '9822012345',
            'city': 'Pune',
            'selected_plan': 'Standard',
            'notes': 'Pilot request for 200 patients/month'
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        with self.app.app_context():
            inq = PilotInquiry.query.filter_by(organization_name='Sahyadri Child Clinic').first()
            self.assertIsNotNone(inq)
            self.assertEqual(inq.selected_plan, 'Standard')

    def test_csrf_protection_enforced_when_enabled(self):
        """When WTF_CSRF_ENABLED=True and TESTING=False, POST without csrf_token is rejected."""
        csrf_app = create_app({
            'TESTING': False,
            'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:',
            'WTF_CSRF_ENABLED': True,
            'SECRET_KEY': 'csrf-test-key'
        })
        # Override DB URI cleanly in memory; create_app already initialized it
        csrf_client = csrf_app.test_client()
        r_missing = csrf_client.post('/login', data={'email': 'x@y.com', 'password': '123'}, follow_redirects=False)
        self.assertEqual(r_missing.status_code, 302)

        # Fetch login page to establish session CSRF token, then submit valid token
        page = csrf_client.get('/login')
        self.assertEqual(page.status_code, 200)
        with csrf_client.session_transaction() as sess:
            tok = sess.get('_csrf_token')
        self.assertIsNotNone(tok)
        r_ok = csrf_client.post('/login', data={'email': 'x@y.com', 'password': '123', 'csrf_token': tok}, follow_redirects=False)
        self.assertEqual(r_ok.status_code, 200)


if __name__ == '__main__':
    unittest.main(verbosity=2)
