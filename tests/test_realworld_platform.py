import hashlib
import hmac
import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app import create_app
from models import (
    db, Admin, Parent, Hospital, HospitalStaff, Doctor, Vaccine, Child,
    VaccinationRecord, InventoryBatch, StockMovement, Appointment,
    SubscriptionPlan, HospitalSubscription, PaymentTransaction, Invoice,
    WebhookEvent, AuditLog, HospitalIssueReport
)
from services.inventory_service import add_or_update_batch, get_vaccine_availability_summary
from services.payment_service import sync_expired_subscriptions
from services.rate_limit_service import reset_rate_limits
from utils import generate_vaccination_schedule


class RealWorldPlatformTestCase(unittest.TestCase):
    def setUp(self):
        reset_rate_limits()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.app = create_app({
            'TESTING': True,
            'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:',
            'WTF_CSRF_ENABLED': False,
            'SECRET_KEY': 'test-realworld-secret',
            'SMS_MODE': 'SIMULATED',
            'MAIL_MODE': 'LIVE',
            'SMTP_HOST': 'smtp.example.com',
            'SMTP_USERNAME': 'test@example.com',
            'SMTP_PASSWORD': 'password',
            'MAIL_DEFAULT_SENDER': 'test@example.com',
            'RAZORPAY_MODE': 'SANDBOX',
            'RAZORPAY_KEY_ID': 'rzp_test_kidbloom123',
            'RAZORPAY_KEY_SECRET': 'rzp_test_secret_xyz',
            'RAZORPAY_WEBHOOK_SECRET': 'whsec_test_secret_abc',
            'RATE_LIMIT_ENABLED': False,
            'STOCK_STALE_DAYS': 7,
            'UPLOAD_FOLDER': os.path.join(self.tmpdir.name, 'uploads'),
            'QR_FOLDER': os.path.join(self.tmpdir.name, 'qr_codes'),
            'PDF_FOLDER': os.path.join(self.tmpdir.name, 'pdf_reports'),
            'BACKUP_FOLDER': os.path.join(self.tmpdir.name, 'backups'),
        })
        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
        self.tmpdir.cleanup()

    def _seed_admin_manually(self):
        admin = Admin(name='CLI Admin', email='cliadmin@kidbloom.org')
        admin.set_password('StrongAdminPass!2026')
        db.session.add(admin)
        db.session.commit()
        return admin

    def _create_hospital_with_staff(self, name, email, verified=True):
        hosp = Hospital(
            name=name,
            hospital_type='Private',
            location='12 MG Road',
            village='Pune',
            city='Pune',
            district='Pune',
            pincode='411001',
            contact_number='+919822001122',
            official_email=email,
            license_number=f'LIC-{name[:4].upper()}',
            verification_status='Verified' if verified else 'Pending Verification',
            last_verified_at=datetime.utcnow() if verified else None,
            subscription_plan='None',
            subscription_status='Inactive'
        )
        db.session.add(hosp)
        db.session.flush()
        staff = HospitalStaff(
            hospital_id=hosp.id,
            name=f'{name} Rep',
            email=email,
            phone='+919822001122',
            is_email_verified=True,
            is_active=True
        )
        staff.set_password('HospPass!123')
        db.session.add(staff)
        db.session.commit()
        return hosp, staff

    def test_01_no_demo_accounts_or_fake_hospitals_seeded(self):
        """Fresh DB must seed ONLY official UIP vaccines & subscription plans—zero demo users/hospitals/stock."""
        with self.app.app_context():
            self.assertEqual(Admin.query.count(), 0)
            self.assertEqual(Parent.query.count(), 0)
            self.assertEqual(Doctor.query.count(), 0)
            self.assertEqual(Hospital.query.count(), 0)
            self.assertEqual(InventoryBatch.query.count(), 0)
            self.assertEqual(PaymentTransaction.query.count(), 0)
            self.assertGreaterEqual(Vaccine.query.count(), 18)
            self.assertEqual(SubscriptionPlan.query.count(), 3)

    def test_02_hospital_onboarding_and_admin_verification_visibility(self):
        """Pending hospitals must stay hidden from parent listings until verified by Admin."""
        with self.app.app_context():
            self._seed_admin_manually()

        # Submit onboarding via /hospital/register
        with self.client.session_transaction() as sess:
            sess['verified_hospital_email'] = 'rep@careclinic.in'
        r_reg = self.client.post('/hospital/register', data={
            'hospital_name': 'Care Kids Clinic',
            'hospital_type': 'Private',
            'license_number': 'MH-PUNE-7788',
            'location': 'FC Road',
            'city': 'Pune',
            'district': 'Pune',
            'pincode': '411004',
            'hospital_phone': '9822011223',
            'rep_name': 'Meera Joshi',
            'rep_email': 'rep@careclinic.in',
            'rep_phone': '9822011224',
            'password': 'ClinicPassword123',
            'confirm_password': 'ClinicPassword123'
        }, follow_redirects=True)
        self.assertEqual(r_reg.status_code, 200)
        self.client.get('/logout')

        # Not visible on public /parent/hospitals while Pending Verification
        r_pub_before = self.client.get('/parent/hospitals')
        self.assertNotIn('Care Kids Clinic', r_pub_before.get_data(as_text=True))

        # Admin verifies the hospital
        with self.app.app_context():
            hosp_id = Hospital.query.filter_by(name='Care Kids Clinic').first().id
        self.client.post('/admin/login', data={'email': 'cliadmin@kidbloom.org', 'password': 'StrongAdminPass!2026'})
        r_ver = self.client.post(f'/admin/hospital/verify/{hosp_id}', data={'verification_status': 'Verified'}, follow_redirects=True)
        self.assertEqual(r_ver.status_code, 200)
        self.client.get('/logout')

        # Now visible on /parent/hospitals
        r_pub_after = self.client.get('/parent/hospitals')
        self.assertIn('Care Kids Clinic', r_pub_after.get_data(as_text=True))

    def test_03_razorpay_order_signature_verification_and_failure_handling(self):
        """Test valid Razorpay order + HMAC signature verification, invalid signature rejection, and payment failure."""
        with self.app.app_context():
            hosp, staff = self._create_hospital_with_staff('Sunrise Clinic', 'rep@sunrise.in', verified=True)
            hosp_id = hosp.id

        self.client.post('/hospital/login', data={'email': 'rep@sunrise.in', 'password': 'HospPass!123'})

        # 1. Create Razorpay order (mocking external HTTP call)
        with patch('services.payment_service.requests.post') as mock_post:
            mock_resp = MagicMock()
            mock_resp.ok = True
            mock_resp.content = b'{"id": "order_rzp_test_001"}'
            mock_resp.json.return_value = {'id': 'order_rzp_test_001', 'amount': 99900, 'currency': 'INR'}
            mock_post.return_value = mock_resp

            r_ord = self.client.post('/hospital/subscription/create-order', json={
                'plan_code': 'standard',
                'idempotency_key': 'idem_sunrise_001'
            })
            self.assertEqual(r_ord.status_code, 200)
            self.assertEqual(r_ord.get_json()['order_id'], 'order_rzp_test_001')

            # Idempotency check: same key returns same order without second API call
            r_ord2 = self.client.post('/hospital/subscription/create-order', json={
                'plan_code': 'standard',
                'idempotency_key': 'idem_sunrise_001'
            })
            self.assertEqual(r_ord2.status_code, 200)
            self.assertEqual(mock_post.call_count, 1)

        # 2. Invalid signature must fail & leave subscription inactive
        r_bad_sig = self.client.post('/hospital/subscription/verify-payment', json={
            'razorpay_order_id': 'order_rzp_test_001',
            'razorpay_payment_id': 'pay_fake_123',
            'razorpay_signature': 'tampered_signature'
        })
        self.assertEqual(r_bad_sig.status_code, 400)
        with self.app.app_context():
            h = db.session.get(Hospital, hosp_id)
            self.assertEqual(h.subscription_status, 'Inactive')
            txn = PaymentTransaction.query.filter_by(razorpay_order_id='order_rzp_test_001').first()
            self.assertEqual(txn.status, 'Failed')

        # 3. Valid HMAC-SHA256 signature activates subscription and issues Invoice
        # Reset order status to Created for fresh valid attempt
        with self.app.app_context():
            txn = PaymentTransaction.query.filter_by(razorpay_order_id='order_rzp_test_001').first()
            txn.status = 'Created'
            db.session.commit()

        valid_sig = hmac.new(b'rzp_test_secret_xyz', b'order_rzp_test_001|pay_valid_999', hashlib.sha256).hexdigest()
        r_ok = self.client.post('/hospital/subscription/verify-payment', json={
            'razorpay_order_id': 'order_rzp_test_001',
            'razorpay_payment_id': 'pay_valid_999',
            'razorpay_signature': valid_sig
        })
        self.assertEqual(r_ok.status_code, 200)
        with self.app.app_context():
            h = db.session.get(Hospital, hosp_id)
            self.assertEqual(h.subscription_status, 'Active')
            self.assertEqual(h.subscription_plan, 'Standard')
            self.assertEqual(Invoice.query.filter_by(hospital_id=hosp_id).count(), 1)

    def test_04_webhook_idempotency_and_subscription_expiry(self):
        """Duplicate Razorpay webhooks must be ignored; expired subscriptions must lose paid status."""
        with self.app.app_context():
            hosp, _ = self._create_hospital_with_staff('Metro Hospital', 'rep@metro.in', verified=True)
            plan = SubscriptionPlan.query.filter_by(code='basic').first()
            txn = PaymentTransaction(
                hospital_id=hosp.id,
                plan_id=plan.id,
                razorpay_order_id='order_wh_001',
                amount_paise=49900,
                status='Created',
                idempotency_key='idem_wh_001'
            )
            db.session.add(txn)
            db.session.commit()
            hosp_id = hosp.id

        payload = json.dumps({
            'id': 'evt_unique_101',
            'event': 'payment.captured',
            'payload': {'payment': {'entity': {'id': 'pay_wh_101', 'order_id': 'order_wh_001'}}}
        }).encode('utf-8')
        sig = hmac.new(b'whsec_test_secret_abc', payload, hashlib.sha256).hexdigest()

        # First webhook activates subscription
        r1 = self.client.post('/webhooks/razorpay', data=payload, headers={
            'X-Razorpay-Signature': sig,
            'X-Razorpay-Event-Id': 'evt_unique_101',
            'Content-Type': 'application/json'
        })
        self.assertEqual(r1.status_code, 200)

        # Duplicate webhook event is safely ignored (only 1 invoice & 1 subscription)
        r2 = self.client.post('/webhooks/razorpay', data=payload, headers={
            'X-Razorpay-Signature': sig,
            'X-Razorpay-Event-Id': 'evt_unique_101',
            'Content-Type': 'application/json'
        })
        self.assertEqual(r2.status_code, 200)
        self.assertIn('Duplicate', r2.get_json()['message'])

        with self.app.app_context():
            self.assertEqual(Invoice.query.filter_by(hospital_id=hosp_id).count(), 1)
            sub = HospitalSubscription.query.filter_by(hospital_id=hosp_id).first()
            self.assertTrue(sub.is_currently_active)
            # Simulate expiry
            sub.expires_at = datetime.utcnow() - timedelta(days=1)
            db.session.commit()
            sync_expired_subscriptions()
            hosp_refreshed = db.session.get(Hospital, hosp_id)
            self.assertEqual(hosp_refreshed.subscription_status, 'Expired')
            self.assertEqual(hosp_refreshed.subscription_plan, 'None')

    def test_05_batch_inventory_reservation_release_administration_and_isolation(self):
        """Test full Parent -> Hospital -> Doctor workflow, stale stock, negative stock guard & cross-hospital isolation."""
        with self.app.app_context():
            hosp_a, _ = self._create_hospital_with_staff('Alpha Clinic', 'rep@alpha.in', verified=True)
            hosp_b, _ = self._create_hospital_with_staff('Beta Clinic', 'rep@beta.in', verified=True)

            doc_a = Doctor(
                name='Dr. Alpha',
                hospital_name=hosp_a.name,
                hospital_id=hosp_a.id,
                registration_id='MCI-ALPHA-1',
                email='doc@alpha.in',
                phone='+919800000001',
                hospital_approval_status='Approved',
                is_active=True
            )
            doc_a.set_password('DocAlpha!123')
            doc_b = Doctor(
                name='Dr. Beta',
                hospital_name=hosp_b.name,
                hospital_id=hosp_b.id,
                registration_id='MCI-BETA-1',
                email='doc@beta.in',
                phone='+919800000002',
                hospital_approval_status='Approved',
                is_active=True
            )
            doc_b.set_password('DocBeta!123')
            db.session.add_all([doc_a, doc_b])

            parent = Parent(
                name='Kavita Rao',
                email='kavita@example.com',
                phone='+919811223344',
                village='Pune',
                district='Pune',
                state='Maharashtra',
                pincode='411001',
                is_verified=True,
                consent_accepted=True
            )
            parent.set_password('KavitaPass!123')
            db.session.add(parent)
            db.session.flush()

            child = Child(
                parent_id=parent.id,
                name='Rohan Rao',
                dob=date.today() - timedelta(days=5),
                gender='Male',
                blood_group='B+',
                birth_weight=3.1,
                birth_height=50.0,
                birth_hospital='Alpha Clinic'
            )
            db.session.add(child)
            db.session.commit()
            generate_vaccination_schedule(child)

            rec = VaccinationRecord.query.filter_by(child_id=child.id).order_by(VaccinationRecord.due_date.asc()).first()
            vac_id = rec.vaccine_id
            rec_id = rec.id
            child_id = child.id
            hosp_a_id = hosp_a.id
            hosp_b_id = hosp_b.id

            # Negative stock rejected
            with self.assertRaises(ValueError):
                add_or_update_batch(hosp_a_id, vac_id, 'Serum', 'BATCH-NEG', -5, date.today() + timedelta(days=90), date.today(), 'hospital', 1, 'Alpha Rep')

            # Add 1 verified dose at Alpha Clinic, and 1 STALE batch at Beta Clinic
            b_a = add_or_update_batch(hosp_a_id, vac_id, 'Serum Institute', 'SII-A1', 1, date.today() + timedelta(days=120), date.today(), 'hospital', 1, 'Alpha Rep')
            b_b = add_or_update_batch(hosp_b_id, vac_id, 'Bharat Biotech', 'BB-STALE', 5, date.today() + timedelta(days=120), date.today(), 'hospital', 2, 'Beta Rep')
            b_b.last_updated = datetime.utcnow() - timedelta(days=15)  # Stale!
            db.session.commit()

            # Verify Beta stale batch shows "Availability not confirmed"
            beta_summary = get_vaccine_availability_summary(hosp_b_id, vac_id)[vac_id]
            self.assertEqual(beta_summary['status_label'], 'Availability not confirmed')
            self.assertEqual(beta_summary['verified_available'], 0)

        # Parent cannot book at Beta (stale stock)
        self.client.post('/login', data={'email': 'kavita@example.com', 'password': 'KavitaPass!123'})
        r_stale_book = self.client.post('/parent/book-appointment', data={
            'child_id': str(child_id),
            'record_id': str(rec_id),
            'hospital_id': str(hosp_b_id),
            'appointment_date': date.today().isoformat(),
            'time_slot': 'Morning (9:00 AM - 12:00 PM)'
        }, follow_redirects=True)
        self.assertIn('does not currently have confirmed verified stock', r_stale_book.get_data(as_text=True))

        # Parent books at Alpha Clinic
        r_book = self.client.post('/parent/book-appointment', data={
            'child_id': str(child_id),
            'record_id': str(rec_id),
            'hospital_id': str(hosp_a_id),
            'appointment_date': date.today().isoformat(),
            'time_slot': 'Morning (9:00 AM - 12:00 PM)'
        }, follow_redirects=True)
        self.assertEqual(r_book.status_code, 200)
        with self.app.app_context():
            appt_id = Appointment.query.filter_by(child_id=child_id).first().id
        self.client.get('/logout')

        # Cross-hospital isolation: Beta staff CANNOT confirm Alpha's appointment
        self.client.post('/hospital/login', data={'email': 'rep@beta.in', 'password': 'HospPass!123'})
        r_cross_hosp = self.client.post(f'/hospital/appointment/{appt_id}/confirm')
        self.assertEqual(r_cross_hosp.status_code, 404)
        self.client.get('/logout')

        # Alpha staff confirms appointment -> reserves 1 dose (available=0, reserved=1)
        self.client.post('/hospital/login', data={'email': 'rep@alpha.in', 'password': 'HospPass!123'})
        r_conf = self.client.post(f'/hospital/appointment/{appt_id}/confirm', follow_redirects=True)
        self.assertEqual(r_conf.status_code, 200)
        with self.app.app_context():
            batch = InventoryBatch.query.filter_by(batch_number='SII-A1').first()
            self.assertEqual(batch.available_quantity, 0)
            self.assertEqual(batch.reserved_quantity, 1)
        self.client.get('/logout')

        # Cross-hospital isolation: Doctor at Beta CANNOT administer Alpha's appointment
        self.client.post('/doctor/login', data={'email': 'doc@beta.in', 'password': 'DocBeta!123'})
        r_cross_doc = self.client.post(f'/doctor/appointment/{appt_id}/administer', data={'given_date': date.today().isoformat()}, follow_redirects=True)
        self.assertIn('belongs to another hospital', r_cross_doc.get_data(as_text=True))
        self.client.get('/logout')

        # Doctor at Alpha administers vaccine -> reserved=0, administered=1, VaccinationRecord=Completed
        self.client.post('/doctor/login', data={'email': 'doc@alpha.in', 'password': 'DocAlpha!123'})
        r_adm = self.client.post(f'/doctor/appointment/{appt_id}/administer', data={
            'given_date': date.today().isoformat(),
            'doctor_notes': 'Left upper arm'
        }, follow_redirects=True)
        self.assertEqual(r_adm.status_code, 200)
        with self.app.app_context():
            batch = InventoryBatch.query.filter_by(batch_number='SII-A1').first()
            self.assertEqual(batch.available_quantity, 0)
            self.assertEqual(batch.reserved_quantity, 0)
            self.assertEqual(batch.administered_quantity, 1)
            rec_db = db.session.get(VaccinationRecord, rec_id)
            self.assertEqual(rec_db.status, 'Completed')
            self.assertEqual(rec_db.batch_number, 'SII-A1')
            movements = [m.movement_type for m in StockMovement.query.filter_by(batch_id=batch.id).order_by(StockMovement.id.asc()).all()]
            self.assertEqual(movements, ['Received', 'Reserved', 'Administered'])

    def test_06_appointment_cancellation_releases_reserved_stock_and_rate_limit_works(self):
        """Cancelling a confirmed appointment releases reserved stock; auth rate limiter enforces 429."""
        with self.app.app_context():
            hosp, _ = self._create_hospital_with_staff('Lotus Clinic', 'rep@lotus.in', verified=True)
            parent = Parent(name='Amit', email='amit@example.com', phone='+919822334455', is_verified=True, consent_accepted=True)
            parent.set_password('AmitPass!123')
            db.session.add(parent)
            db.session.flush()
            child = Child(parent_id=parent.id, name='Tara', dob=date.today(), gender='Female', blood_group='A+', birth_weight=3.0, birth_height=49.0, birth_hospital='Lotus')
            db.session.add(child)
            db.session.commit()
            generate_vaccination_schedule(child)
            rec = VaccinationRecord.query.filter_by(child_id=child.id).first()
            add_or_update_batch(hosp.id, rec.vaccine_id, 'Serum', 'LOTUS-B1', 2, date.today() + timedelta(days=90), date.today(), 'hospital', 1, 'Lotus Rep')
            db.session.commit()
            hosp_id, child_id, rec_id = hosp.id, child.id, rec.id

        self.client.post('/login', data={'email': 'amit@example.com', 'password': 'AmitPass!123'})
        self.client.post('/parent/book-appointment', data={
            'child_id': str(child_id), 'record_id': str(rec_id),
            'hospital_id': str(hosp_id), 'appointment_date': date.today().isoformat(),
            'time_slot': 'Morning (9:00 AM - 12:00 PM)'
        })
        with self.app.app_context():
            appt_id = Appointment.query.filter_by(child_id=child_id).first().id
        self.client.get('/logout')

        self.client.post('/hospital/login', data={'email': 'rep@lotus.in', 'password': 'HospPass!123'})
        self.client.post(f'/hospital/appointment/{appt_id}/confirm')
        self.client.get('/logout')

        with self.app.app_context():
            b = InventoryBatch.query.filter_by(batch_number='LOTUS-B1').first()
            self.assertEqual((b.available_quantity, b.reserved_quantity), (1, 1))

        # Parent cancels -> reserved stock released back to available
        self.client.post('/login', data={'email': 'amit@example.com', 'password': 'AmitPass!123'})
        self.client.post(f'/parent/appointment/{appt_id}/cancel')
        with self.app.app_context():
            b = InventoryBatch.query.filter_by(batch_number='LOTUS-B1').first()
            self.assertEqual((b.available_quantity, b.reserved_quantity), (2, 0))

        # Logout before testing login rate limiter
        self.client.get('/logout')
        self.app.config['RATE_LIMIT_ENABLED'] = True
        self.app.config['AUTH_RATE_LIMIT_MAX'] = 3
        reset_rate_limits()
        for _ in range(3):
            r = self.client.post('/login', data={'email': 'brute@example.com', 'password': 'wrong'})
            self.assertEqual(r.status_code, 200)
        r_blocked = self.client.post('/login', data={'email': 'brute@example.com', 'password': 'wrong'})
        self.assertEqual(r_blocked.status_code, 429)

    def test_07_cli_create_admin_command_works_without_hardcoded_creds(self):
        """Protected CLI create-admin creates hashed admin and rejects weak passwords."""
        runner = self.app.test_cli_runner()
        res_weak = runner.invoke(args=['create-admin', '--email', 'weak@kidbloom.org', '--password', 'short'])
        self.assertNotEqual(res_weak.exit_code, 0)

        res_ok = runner.invoke(args=['create-admin', '--email', 'secadmin@kidbloom.org', '--name', 'Sec Admin', '--password', 'VerySecureAdmin#2026'])
        self.assertEqual(res_ok.exit_code, 0)
        with self.app.app_context():
            adm = Admin.query.filter_by(email='secadmin@kidbloom.org').first()
            self.assertIsNotNone(adm)
            self.assertTrue(adm.check_password('VerySecureAdmin#2026'))

    def test_08_reschedule_loads_db_hospitals_without_lat_lon(self):
        """Reschedule dynamically loads available DB hospitals, and hospital forms/model have zero lat/lon fields."""
        with self.app.app_context():
            hosp1, _ = self._create_hospital_with_staff('NMMC Urban Health Post (UHP) Sector 15 Nerul', 'uhp@nerul.in', verified=True)
            hosp2, _ = self._create_hospital_with_staff('Terna Speciality Hospital & Research Centre', 'terna@nerul.in', verified=True)
            parent = Parent(name='Priya Nair', email='priya@example.com', phone='+919833001122', is_verified=True, consent_accepted=True)
            parent.set_password('PriyaPass!123')
            db.session.add(parent)
            db.session.flush()
            child = Child(parent_id=parent.id, name='Aarav', dob=date.today() - timedelta(days=3), gender='Male', blood_group='O+', birth_weight=3.0, birth_height=49.5, birth_hospital='Terna')
            db.session.add(child)
            db.session.commit()
            generate_vaccination_schedule(child)
            rec = VaccinationRecord.query.filter_by(child_id=child.id).order_by(VaccinationRecord.due_date.asc()).first()
            rec_id = rec.id
            hosp2_id = hosp2.id
            self.assertFalse(hasattr(Hospital, 'latitude'))
            self.assertFalse(hasattr(Hospital, 'longitude'))

        # Hospital register form omits Latitude / Longitude
        r_hreg = self.client.get('/hospital/register')
        html_hreg = r_hreg.get_data(as_text=True)
        self.assertNotIn('name="latitude"', html_hreg)
        self.assertNotIn('name="longitude"', html_hreg)

        # Hospital profile works cleanly without lat/lon
        self.client.post('/hospital/login', data={'email': 'uhp@nerul.in', 'password': 'HospPass!123'})
        r_prof = self.client.get('/hospital/profile')
        self.assertNotIn('name="latitude"', r_prof.get_data(as_text=True))
        self.client.post('/hospital/profile', data={
            'location': 'Sector 15 Nerul',
            'city': 'Navi Mumbai',
            'district': 'Navi Mumbai',
            'timings': '24 Hours Open',
            'services_offered': 'Child Immunization'
        }, follow_redirects=True)
        self.client.get('/logout')

        # Parent opens reschedule page -> both DB hospitals loaded dynamically and rescheduling completes
        self.client.post('/login', data={'email': 'priya@example.com', 'password': 'PriyaPass!123'})
        r_res_get = self.client.get(f'/parent/reschedule/{rec_id}')
        body = r_res_get.get_data(as_text=True)
        self.assertIn('NMMC Urban Health Post (UHP) Sector 15 Nerul', body)
        self.assertIn('Terna Speciality Hospital &amp; Research Centre', body)

        pref_date = (date.today() + timedelta(days=5)).isoformat()
        r_avail = self.client.get(f'/parent/reschedule-availability?hospital_id={hosp2_id}&date={pref_date}&time=Morning+(9%3A00+AM+-+12%3A00+PM)')
        self.assertEqual(r_avail.status_code, 200)
        self.assertEqual(r_avail.get_json()['status'], 'success')

        r_res_post = self.client.post(f'/parent/reschedule/{rec_id}', data={
            'reason': 'Parent out of village / traveling',
            'preferred_date': pref_date,
            'preferred_time': 'Morning (9:00 AM - 12:00 PM)',
            'hospital_id': str(hosp2_id)
        }, follow_redirects=True)
        self.assertEqual(r_res_post.status_code, 200)
        self.assertIn('Reschedule request submitted successfully', r_res_post.get_data(as_text=True))

    def test_09_admin_cannot_grant_subscription_and_hospital_only_billing_enforced(self):
        """Admin_Granted endpoint is gone, and only HospitalStaff can view or buy subscriptions."""
        with self.app.app_context():
            self._seed_admin_manually()
            hosp, _ = self._create_hospital_with_staff('Civic Hospital', 'rep@civic.in', verified=True)
            doc = Doctor(name='Dr. Civic', hospital_name=hosp.name, hospital_id=hosp.id, registration_id='MCI-CIVIC', email='doc@civic.in', phone='+919822112233', hospital_approval_status='Approved', is_active=True)
            doc.set_password('DocCivic!123')
            parent = Parent(name='Sonal', email='sonal@example.com', phone='+919844556677', is_verified=True, consent_accepted=True)
            parent.set_password('SonalPass!123')
            db.session.add_all([doc, parent])
            db.session.commit()

        # Admin monitor works without grant form; old grant URL is 404
        self.client.post('/admin/login', data={'email': 'cliadmin@kidbloom.org', 'password': 'StrongAdminPass!2026'})
        r_adm_subs = self.client.get('/admin/subscriptions')
        self.assertEqual(r_adm_subs.status_code, 200)
        self.assertNotIn('Admin_Granted', r_adm_subs.get_data(as_text=True))
        r_grant = self.client.post('/admin/subscriptions/audited-grant', data={'hospital_id': '1', 'plan_id': '1', 'justification': 'Should not exist'})
        self.assertEqual(r_grant.status_code, 404)
        self.client.get('/logout')

        # Unauthenticated Subscribe (/hospital/subscription) redirects to Hospital Login, not Parent Login
        r_unauth_sub = self.client.get('/hospital/subscription')
        self.assertEqual(r_unauth_sub.status_code, 302)
        self.assertIn('/hospital/login', r_unauth_sub.headers.get('Location', ''))

        # Logging in as hospital representative with next=/hospital/subscription lands on subscription page
        with self.app.app_context():
            self._create_hospital_with_staff('Sub Redirect Hosp', 'rep@subredir.in', verified=True)
        r_h_login = self.client.post('/hospital/login', data={
            'email': 'rep@subredir.in',
            'password': 'HospPass!123',
            'next': '/hospital/subscription'
        }, follow_redirects=False)
        self.assertEqual(r_h_login.status_code, 302)
        self.assertTrue(r_h_login.headers.get('Location', '').endswith('/hospital/subscription'))
        self.client.get('/logout')

        # Parent cannot access or pay for hospital subscription
        self.client.post('/login', data={'email': 'sonal@example.com', 'password': 'SonalPass!123'})
        r_p_sub = self.client.get('/hospital/subscription')
        self.assertEqual(r_p_sub.status_code, 302)
        r_p_ord = self.client.post('/hospital/subscription/create-order', json={'plan_code': 'basic'})
        self.assertEqual(r_p_ord.status_code, 403)
        self.client.get('/logout')

        # Doctor cannot access or pay for hospital subscription
        self.client.post('/doctor/login', data={'email': 'doc@civic.in', 'password': 'DocCivic!123'})
        r_d_sub = self.client.get('/hospital/subscription')
        self.assertEqual(r_d_sub.status_code, 302)
        r_d_ver = self.client.post('/hospital/subscription/verify-payment', json={'razorpay_order_id': 'x'})
        self.assertEqual(r_d_ver.status_code, 403)

    def test_10_razorpay_unconfigured_or_cancelled_payment_does_not_activate(self):
        """Unconfigured Razorpay mode and cancelled checkouts must never activate a subscription."""
        with self.app.app_context():
            hosp, _ = self._create_hospital_with_staff('Gateway Test Hosp', 'rep@gwtest.in', verified=True)
            plan = SubscriptionPlan.query.filter_by(code='basic').first()
            hosp_id = hosp.id
            plan_id = plan.id

        self.client.post('/hospital/login', data={'email': 'rep@gwtest.in', 'password': 'HospPass!123'})

        # Case 1: Gateway UNCONFIGURED
        self.app.config['RAZORPAY_MODE'] = 'UNCONFIGURED'
        self.app.config['RAZORPAY_KEY_ID'] = ''
        self.app.config['RAZORPAY_KEY_SECRET'] = ''
        r_unconf_page = self.client.get('/hospital/subscription')
        self.assertIn('Razorpay Gateway Not Configured', r_unconf_page.get_data(as_text=True))
        r_unconf_ord = self.client.post('/hospital/subscription/create-order', json={'plan_code': 'basic'})
        self.assertEqual(r_unconf_ord.status_code, 503)

        # Case 2: Cancelled checkout leaves status Failed & hospital Inactive
        with self.app.app_context():
            txn = PaymentTransaction(
                hospital_id=hosp_id, plan_id=plan_id, razorpay_order_id='order_cancel_01',
                amount_paise=49900, status='Created', idempotency_key='idem_cancel_01'
            )
            db.session.add(txn)
            db.session.commit()
        r_fail = self.client.post('/hospital/subscription/record-failure', json={
            'razorpay_order_id': 'order_cancel_01',
            'reason': 'Checkout dismissed by user'
        })
        self.assertEqual(r_fail.status_code, 200)
        with self.app.app_context():
            self.assertEqual(db.session.get(Hospital, hosp_id).subscription_status, 'Inactive')
            self.assertEqual(PaymentTransaction.query.filter_by(razorpay_order_id='order_cancel_01').first().status, 'Failed')

    def test_11_orphaned_reschedule_slot_seats_do_not_block_bookings(self):
        """Orphaned RescheduleSlotSeat rows (including colliding request_ids) must not block open slots."""
        from models import RescheduleRequest, RescheduleSlotSeat

        pref_date = date.today() + timedelta(days=6)
        slot_time = 'Morning (9:00 AM - 12:00 PM)'

        with self.app.app_context():
            hosp, _ = self._create_hospital_with_staff('Slot Test Clinic', 'rep@slottest.in', verified=True)
            parent = Parent(name='Meera', email='meera@example.com', phone='+919855443322', is_verified=True, consent_accepted=True)
            parent.set_password('MeeraPass!123')
            db.session.add(parent)
            db.session.flush()

            child = Child(parent_id=parent.id, name='Dev', dob=date.today() - timedelta(days=30), gender='Male', blood_group='O+', birth_weight=3.0, birth_height=49.5, birth_hospital='Clinic')
            db.session.add(child)
            db.session.flush()

            bcg = Vaccine.query.filter_by(name='BCG').first()
            rec = VaccinationRecord(child_id=child.id, vaccine_id=bcg.id, due_date=date.today(), status='Missed')
            db.session.add(rec)
            db.session.flush()

            # Simulate orphaned seats left behind by deleted requests (including request_id=1 which the next insert gets)
            db.session.add(RescheduleSlotSeat(request_id=1, hospital_id=hosp.id, preferred_date=pref_date, preferred_time=slot_time, seat_number=1))
            db.session.add(RescheduleSlotSeat(request_id=999, hospital_id=hosp.id, preferred_date=pref_date, preferred_time=slot_time, seat_number=2))
            db.session.commit()

            hosp_id = hosp.id
            rec_id = rec.id
            parent_id = parent.id

        self.client.post('/login', data={'email': 'meera@example.com', 'password': 'MeeraPass!123'})

        # Availability API must ignore orphaned seats and report 0/10 booked
        r_avail = self.client.get(
            f'/parent/reschedule-availability?hospital_id={hosp_id}&date={pref_date.isoformat()}&time=Morning+(9%3A00+AM+-+12%3A00+PM)'
        )
        self.assertEqual(r_avail.status_code, 200)
        avail_json = r_avail.get_json()
        self.assertEqual(avail_json['booked'], 0)
        self.assertEqual(avail_json['remaining'], 10)
        self.assertFalse(avail_json['full'])

        # Submitting reschedule must succeed even when SQLite assigns id=1 (matching the orphaned seat)
        r_post = self.client.post(f'/parent/reschedule/{rec_id}', data={
            'reason': 'Child was unwell / fever',
            'preferred_date': pref_date.isoformat(),
            'preferred_time': slot_time,
            'hospital_id': str(hosp_id)
        }, follow_redirects=True)
        self.assertEqual(r_post.status_code, 200)
        self.assertIn('Reschedule request submitted successfully', r_post.get_data(as_text=True))

        # Deleting the parent via ORM must cascade and remove the RescheduleSlotSeat too
        with self.app.app_context():
            self.assertEqual(RescheduleRequest.query.count(), 1)
            self.assertEqual(RescheduleSlotSeat.query.count(), 1)
            p_db = db.session.get(Parent, parent_id)
            db.session.delete(p_db)
            db.session.commit()
            self.assertEqual(RescheduleRequest.query.count(), 0)
            self.assertEqual(RescheduleSlotSeat.query.count(), 0)

    def test_12_reschedule_slot_capacity_enforced_and_freed_on_rejection(self):
        """Slots enforce max 10 active bookings and free up seats when a request is rejected."""
        from models import RescheduleRequest, RescheduleSlotSeat

        pref_date = date.today() + timedelta(days=7)
        slot_time = 'Morning (9:00 AM - 12:00 PM)'

        with self.app.app_context():
            hosp, _ = self._create_hospital_with_staff('Cap Test Clinic', 'rep@captest.in', verified=True)
            doc = Doctor(
                name='Dr. Cap', hospital_name=hosp.name, hospital_id=hosp.id,
                registration_id='MCI-CAP-01', email='doc@captest.in', phone='+919822334455',
                hospital_approval_status='Approved', is_active=True
            )
            doc.set_password('DocCap!123')
            parent = Parent(name='Kiran', email='kiran@example.com', phone='+919866554433', is_verified=True, consent_accepted=True)
            parent.set_password('KiranPass!123')
            db.session.add_all([doc, parent])
            db.session.flush()

            child = Child(parent_id=parent.id, name='Rohan', dob=date.today() - timedelta(days=30), gender='Male', blood_group='B+', birth_weight=3.1, birth_height=50.0, birth_hospital='Clinic')
            db.session.add(child)
            db.session.flush()

            vaccines = Vaccine.query.order_by(Vaccine.id.asc()).limit(11).all()
            records = []
            for v in vaccines:
                r = VaccinationRecord(child_id=child.id, vaccine_id=v.id, due_date=date.today(), status='Upcoming')
                db.session.add(r)
                records.append(r)
            db.session.commit()

            hosp_id = hosp.id
            rec_ids = [r.id for r in records]

        self.client.post('/login', data={'email': 'kiran@example.com', 'password': 'KiranPass!123'})
        for i in range(10):
            resp = self.client.post(f'/parent/reschedule/{rec_ids[i]}', data={
                'reason': 'Parent out of village / traveling',
                'preferred_date': pref_date.isoformat(),
                'preferred_time': slot_time,
                'hospital_id': str(hosp_id)
            }, follow_redirects=True)
            self.assertIn('Reschedule request submitted successfully', resp.get_data(as_text=True))

        # 11th request for the same slot must be blocked
        resp_11 = self.client.post(f'/parent/reschedule/{rec_ids[10]}', data={
            'reason': 'Parent out of village / traveling',
            'preferred_date': pref_date.isoformat(),
            'preferred_time': slot_time,
            'hospital_id': str(hosp_id)
        }, follow_redirects=True)
        self.assertIn('This slot is fully booked', resp_11.get_data(as_text=True))
        self.client.get('/logout')

        # Doctor rejects one request -> frees a seat
        with self.app.app_context():
            first_req_id = RescheduleRequest.query.order_by(RescheduleRequest.id.asc()).first().id
        self.client.post('/doctor/login', data={'email': 'doc@captest.in', 'password': 'DocCap!123'})
        self.client.post(f'/doctor/reject-reschedule/{first_req_id}', data={'doctor_remarks': 'Slot adjusted'}, follow_redirects=True)
        self.client.get('/logout')

        # Now the 11th request can book the freed seat
        self.client.post('/login', data={'email': 'kiran@example.com', 'password': 'KiranPass!123'})
        resp_retry = self.client.post(f'/parent/reschedule/{rec_ids[10]}', data={
            'reason': 'Parent out of village / traveling',
            'preferred_date': pref_date.isoformat(),
            'preferred_time': slot_time,
            'hospital_id': str(hosp_id)
        }, follow_redirects=True)
        self.assertIn('Reschedule request submitted successfully', resp_retry.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(RescheduleSlotSeat.query.count(), 10)

    def test_13_dashboard_cards_overdue_sync_and_no_future_record_given(self):
        """Parent hides Immunization Score; Doctor hides Upcoming Vaccinations; overdue syncs to Missed; future doses block Record Given."""
        with self.app.app_context():
            hosp, _ = self._create_hospital_with_staff('Sync Test Clinic', 'rep@synctest.in', verified=True)
            doc = Doctor(
                name='Dr. Sync', hospital_name=hosp.name, hospital_id=hosp.id,
                registration_id='MCI-SYNC-01', email='doc@synctest.in', phone='+919822998877',
                hospital_approval_status='Approved', is_active=True
            )
            doc.set_password('DocSync!123')
            parent = Parent(name='Neha', email='neha@example.com', phone='+919877665544', is_verified=True, consent_accepted=True)
            parent.set_password('NehaPass!123')
            db.session.add_all([doc, parent])
            db.session.flush()

            child = Child(parent_id=parent.id, name='Tara', dob=date.today() - timedelta(days=10), gender='Female', blood_group='O+', birth_weight=3.0, birth_height=49.0, birth_hospital='Sync')
            db.session.add(child)
            db.session.flush()

            vaccines = Vaccine.query.order_by(Vaccine.id.asc()).limit(3).all()
            past_rec = VaccinationRecord(child_id=child.id, vaccine_id=vaccines[0].id, due_date=date.today() - timedelta(days=3), status='Upcoming')
            today_rec = VaccinationRecord(child_id=child.id, vaccine_id=vaccines[1].id, due_date=date.today(), status='Upcoming')
            future_rec = VaccinationRecord(child_id=child.id, vaccine_id=vaccines[2].id, due_date=date.today() + timedelta(days=10), status='Upcoming')
            db.session.add_all([past_rec, today_rec, future_rec])
            db.session.commit()
            past_id, today_id, future_id = past_rec.id, today_rec.id, future_rec.id

        # Parent dashboard hides Immunization Score
        self.client.post('/login', data={'email': 'neha@example.com', 'password': 'NehaPass!123'})
        r_p = self.client.get('/parent/dashboard')
        self.assertEqual(r_p.status_code, 200)
        self.assertNotIn('Immunization Score', r_p.get_data(as_text=True))
        self.client.get('/logout')

        # Doctor dashboard hides Upcoming Vaccinations card & Upcoming activity rows, and syncs overdue to Missed
        self.client.post('/doctor/login', data={'email': 'doc@synctest.in', 'password': 'DocSync!123'})
        r_d = self.client.get('/doctor/dashboard')
        html_d = r_d.get_data(as_text=True)
        self.assertEqual(r_d.status_code, 200)
        self.assertNotIn('Upcoming Vaccinations', html_d)
        self.assertNotIn('badge-status-upcoming', html_d)

        with self.app.app_context():
            self.assertEqual(db.session.get(VaccinationRecord, past_id).status, 'Missed')
            self.assertEqual(db.session.get(VaccinationRecord, today_id).status, 'Upcoming')

        # Doctor approvals shows Record Given only for due-today, not future dose
        r_app = self.client.get('/doctor/approvals')
        html_app = r_app.get_data(as_text=True)
        self.assertIn(f'#verify{today_id}', html_app)
        self.assertNotIn(f'#verify{future_id}', html_app)

        # Direct POST to approve future dose is rejected
        r_fut = self.client.post(f'/doctor/approve-vaccine/{future_id}', data={'given_date': date.today().isoformat()}, follow_redirects=True)
        self.assertIn('before their scheduled due date', r_fut.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(db.session.get(VaccinationRecord, future_id).status, 'Upcoming')

        # Direct POST to approve due-today dose succeeds
        r_tod = self.client.post(f'/doctor/approve-vaccine/{today_id}', data={'given_date': date.today().isoformat()}, follow_redirects=True)
        self.assertIn('marked Completed', r_tod.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(db.session.get(VaccinationRecord, today_id).status, 'Completed')


if __name__ == '__main__':
    unittest.main(verbosity=2)
