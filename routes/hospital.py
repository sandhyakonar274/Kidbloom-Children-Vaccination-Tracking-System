import json
import os
import re
from datetime import datetime, date
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, jsonify, current_app
from flask_login import login_user, login_required, current_user, logout_user
from werkzeug.utils import secure_filename
from models import (
    db, Hospital, HospitalStaff, Doctor, Vaccine, InventoryBatch,
    StockMovement, Appointment, SubscriptionPlan, HospitalSubscription,
    PaymentTransaction, Invoice, WebhookEvent, VerificationDocument,
    Notification
)
from services.sms_service import normalize_phone_number, dispatch_sms
from services.rate_limit_service import check_rate_limit
from services.payment_service import (
    ensure_subscription_plans, get_gateway_status, create_razorpay_order,
    verify_razorpay_signature, verify_webhook_signature,
    activate_subscription_from_payment, record_failed_payment,
    sync_expired_subscriptions
)
from services.inventory_service import (
    add_or_update_batch, reserve_dose_for_appointment,
    release_dose_for_appointment, get_vaccine_availability_summary
)
from utils import record_audit_log

hospital_bp = Blueprint('hospital', __name__)
ALLOWED_DOC_EXTS = {'png', 'jpg', 'jpeg', 'webp', 'pdf'}


def _allowed_doc(filename):
    return bool(filename and '.' in filename and filename.rsplit('.', 1)[-1].lower() in ALLOWED_DOC_EXTS)


@hospital_bp.before_request
def check_hospital_role():
    public_endpoints = {
        'hospital.register',
        'hospital.login',
        'hospital.razorpay_webhook'
    }
    if request.endpoint in public_endpoints:
        return None
    if not current_user.is_authenticated:
        if request.is_json or request.path.startswith('/hospital/subscription/'):
            return jsonify({'status': 'error', 'message': 'Hospital representative login required.'}), 401
        flash('Please sign in with your hospital representative account to continue.', 'warning')
        return redirect(url_for('hospital.login', next=request.full_path.rstrip('?')))
    if not isinstance(current_user, HospitalStaff):
        if request.is_json or request.path.startswith('/hospital/subscription/'):
            return jsonify({'status': 'error', 'message': 'Hospital representative access required.'}), 403
        flash('Access denied. Hospital representative login required.', 'danger')
        return redirect(url_for('hospital.login'))
    if not current_user.is_active:
        logout_user()
        flash('Your hospital representative account is inactive.', 'danger')
        return redirect(url_for('hospital.login'))


@hospital_bp.route('/hospital/register', methods=['GET', 'POST'])
def register():
    if current_user.is_authenticated and isinstance(current_user, HospitalStaff):
        return redirect(url_for('hospital.dashboard'))

    if request.method == 'POST':
        allowed, retry_after = check_rate_limit('hospital_register')
        if not allowed:
            flash(f'Too many registration attempts. Please wait {retry_after} seconds.', 'warning')
            return render_template('hospital/register.html', form_data=request.form), 429

        hosp_name = request.form.get('hospital_name', '').strip()
        hospital_type = request.form.get('hospital_type', 'Private').strip()
        location = request.form.get('location', '').strip()
        city = request.form.get('city', '').strip()
        district = request.form.get('district', '').strip() or city
        pincode = request.form.get('pincode', '').strip()
        raw_hosp_phone = request.form.get('hospital_phone', '').strip()
        hosp_phone, hosp_phone_err = normalize_phone_number(raw_hosp_phone)
        official_email = request.form.get('official_email', '').strip().lower()
        timings = request.form.get('timings', '9:00 AM - 6:00 PM').strip()
        services_offered = request.form.get('services_offered', 'Child Immunization & Pediatric Care').strip()
        license_number = request.form.get('license_number', '').strip()

        rep_name = request.form.get('rep_name', '').strip()
        role_title = request.form.get('role_title', 'Hospital Administrator').strip() or 'Hospital Administrator'
        rep_email = request.form.get('rep_email', '').strip().lower()
        raw_rep_phone = request.form.get('rep_phone', '').strip()
        rep_phone, rep_phone_err = normalize_phone_number(raw_rep_phone)
        password = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')

        if not all([hosp_name, location, city, pincode, rep_name, rep_email, license_number, password]):
            flash('Please fill in all required hospital and representative fields.', 'danger')
            return render_template('hospital/register.html', form_data=request.form)

        if not re.fullmatch(r'\d{6}', pincode):
            flash('Please enter a valid 6-digit PIN code.', 'danger')
            return render_template('hospital/register.html', form_data=request.form)

        if hosp_phone_err or rep_phone_err:
            flash(hosp_phone_err or rep_phone_err, 'danger')
            return render_template('hospital/register.html', form_data=request.form)

        if session.get('verified_hospital_email') != rep_email:
            flash('Please verify the representative email address via OTP before submitting.', 'warning')
            return render_template('hospital/register.html', form_data=request.form)

        if len(password) < 8 or password != confirm_password:
            flash('Password must be at least 8 characters and match confirmation.', 'danger')
            return render_template('hospital/register.html', form_data=request.form)

        if HospitalStaff.query.filter(db.func.lower(HospitalStaff.email) == rep_email).first():
            flash('A hospital representative with this email already exists.', 'warning')
            return render_template('hospital/register.html', form_data=request.form)

        doc_rel_path = None
        if 'verification_doc' in request.files:
            f = request.files['verification_doc']
            if f and f.filename:
                if not _allowed_doc(f.filename):
                    flash('Verification document must be PNG, JPG, JPEG, WEBP, or PDF.', 'danger')
                    return render_template('hospital/register.html', form_data=request.form)
                safe_name = secure_filename(f.filename)
                ext = safe_name.rsplit('.', 1)[-1].lower()
                fname = f"hosp_doc_{int(datetime.utcnow().timestamp())}.{ext}"
                f.save(os.path.join(current_app.config['UPLOAD_FOLDER'], fname))
                doc_rel_path = f"uploads/{fname}"

        hospital = Hospital(
            name=hosp_name,
            hospital_type=hospital_type if hospital_type in ('Government', 'Private') else 'Private',
            location=location,
            village=city,
            city=city,
            district=district,
            pincode=pincode,
            contact_number=hosp_phone,
            official_email=official_email or rep_email,
            timings=timings,
            services_offered=services_offered,
            license_number=license_number,
            registration_doc_path=doc_rel_path,
            verification_status='Pending Verification',
            subscription_plan='None',
            subscription_status='Inactive'
        )
        db.session.add(hospital)
        db.session.flush()

        staff = HospitalStaff(
            hospital_id=hospital.id,
            name=rep_name,
            role_title=role_title,
            email=rep_email,
            phone=rep_phone,
            is_email_verified=True,
            is_phone_verified=False,
            is_active=True
        )
        staff.set_password(password)
        db.session.add(staff)
        db.session.flush()

        if doc_rel_path:
            db.session.add(VerificationDocument(
                hospital_id=hospital.id,
                doc_type='Hospital Registration / License',
                file_path=doc_rel_path,
                uploaded_by_staff_id=staff.id,
                review_status='Pending'
            ))

        record_audit_log(
            'hospital_onboarding_submitted',
            'hospital',
            hospital.id,
            f'{hosp_name} ({city} - {pincode}) submitted for admin verification by {rep_email}',
            actor_role='hospital',
            actor_id=staff.id,
            actor_email=rep_email
        )
        db.session.commit()
        session.pop('verified_hospital_email', None)

        login_user(staff)
        flash('Hospital onboarding submitted! An administrator will verify your institutional details before public listing.', 'success')
        return redirect(url_for('hospital.dashboard'))

    return render_template('hospital/register.html')


@hospital_bp.route('/hospital/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated and isinstance(current_user, HospitalStaff):
        return redirect(url_for('hospital.dashboard'))

    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        allowed, retry_after = check_rate_limit('hospital_login', email)
        if not allowed:
            flash(f'Too many login attempts. Please wait {retry_after} seconds.', 'danger')
            return render_template('hospital/login.html'), 429

        staff = HospitalStaff.query.filter(db.func.lower(HospitalStaff.email) == email).first()
        if staff and staff.check_password(password):
            if not staff.is_active:
                flash('Your hospital representative account has been deactivated.', 'danger')
                return render_template('hospital/login.html')
            login_user(staff)
            record_audit_log(
                'hospital_staff_login',
                'hospital',
                staff.hospital_id,
                f'Hospital representative {staff.email} signed in',
                actor_role='hospital',
                actor_id=staff.id,
                actor_email=staff.email,
                commit=True
            )
            flash(f'Welcome, {staff.name} ({staff.hospital.name}).', 'success')
            next_url = (request.form.get('next') or request.args.get('next') or '').strip()
            if next_url.startswith('/hospital/') and not next_url.startswith('//'):
                return redirect(next_url)
            return redirect(url_for('hospital.dashboard'))
        flash('Invalid hospital representative credentials.', 'danger')

    return render_template('hospital/login.html')


@hospital_bp.route('/hospital/dashboard')
def dashboard():
    sync_expired_subscriptions()
    hospital = Hospital.query.get_or_404(current_user.hospital_id)
    batches = InventoryBatch.query.filter_by(hospital_id=hospital.id, is_active=True).all()
    stale_days = current_app.config.get('STOCK_STALE_DAYS', 7)
    stale_count = sum(1 for b in batches if b.is_stale(stale_days) and not b.is_expired)
    expired_batches = sum(1 for b in batches if b.is_expired)
    total_available_doses = sum(b.available_quantity for b in batches if not b.is_expired and b.verification_status == 'Verified' and not b.is_stale(stale_days))
    pending_appts = Appointment.query.filter_by(hospital_id=hospital.id, status='Requested').count()
    confirmed_appts = Appointment.query.filter_by(hospital_id=hospital.id, status='Confirmed').count()
    doctors_count = Doctor.query.filter_by(hospital_id=hospital.id, is_active=True).count()
    notifications = Notification.query.filter_by(hospital_id=hospital.id).order_by(Notification.created_at.desc()).limit(5).all()

    return render_template(
        'hospital/dashboard.html',
        hospital=hospital,
        active_sub=hospital.active_subscription,
        batches_count=len(batches),
        stale_count=stale_count,
        expired_batches=expired_batches,
        total_available_doses=total_available_doses,
        pending_appts=pending_appts,
        confirmed_appts=confirmed_appts,
        doctors_count=doctors_count,
        notifications=notifications
    )


@hospital_bp.route('/hospital/profile', methods=['GET', 'POST'])
def profile():
    hospital = Hospital.query.get_or_404(current_user.hospital_id)
    if request.method == 'POST':
        hospital.location = request.form.get('location', hospital.location).strip()
        hospital.city = request.form.get('city', hospital.city or '').strip()
        hospital.village = hospital.city or hospital.village
        hospital.district = request.form.get('district', hospital.district).strip()
        hospital.timings = request.form.get('timings', hospital.timings).strip()
        hospital.services_offered = request.form.get('services_offered', hospital.services_offered).strip()
        raw_phone = request.form.get('contact_number', '').strip()
        if raw_phone:
            norm, err = normalize_phone_number(raw_phone)
            if err:
                flash(err, 'danger')
                return redirect(url_for('hospital.profile'))
            hospital.contact_number = norm

        if 'verification_doc' in request.files:
            f = request.files['verification_doc']
            if f and f.filename:
                if not _allowed_doc(f.filename):
                    flash('Document must be PNG, JPG, JPEG, WEBP, or PDF.', 'danger')
                    return redirect(url_for('hospital.profile'))
                safe_name = secure_filename(f.filename)
                ext = safe_name.rsplit('.', 1)[-1].lower()
                fname = f"hosp_doc_{hospital.id}_{int(datetime.utcnow().timestamp())}.{ext}"
                f.save(os.path.join(current_app.config['UPLOAD_FOLDER'], fname))
                rel = f"uploads/{fname}"
                hospital.registration_doc_path = rel
                db.session.add(VerificationDocument(
                    hospital_id=hospital.id,
                    doc_type=request.form.get('doc_type', 'Supporting Document'),
                    file_path=rel,
                    uploaded_by_staff_id=current_user.id,
                    review_status='Pending'
                ))

        record_audit_log('hospital_profile_updated', 'hospital', hospital.id, f'Updated profile for {hospital.name}',
                         actor_role='hospital', actor_id=current_user.id, actor_email=current_user.email)
        db.session.commit()
        flash('Hospital institutional profile updated.', 'success')
        return redirect(url_for('hospital.profile'))

    docs = VerificationDocument.query.filter_by(hospital_id=hospital.id).order_by(VerificationDocument.uploaded_at.desc()).all()
    return render_template('hospital/profile.html', hospital=hospital, docs=docs)


@hospital_bp.route('/hospital/staff', methods=['GET', 'POST'])
def staff():
    hospital = Hospital.query.get_or_404(current_user.hospital_id)
    doctors = Doctor.query.filter_by(hospital_id=hospital.id).order_by(Doctor.created_at.desc()).all()

    if request.method == 'POST':
        action = request.form.get('action', 'create')
        if action == 'toggle':
            doc_id = request.form.get('doctor_id', type=int)
            doc = Doctor.query.filter_by(id=doc_id, hospital_id=hospital.id).first_or_404()
            doc.is_active = not doc.is_active
            doc.hospital_approval_status = 'Approved' if doc.is_active else 'Rejected'
            record_audit_log('hospital_doctor_toggled', 'doctor', doc.id,
                             f'Dr. {doc.name} active={doc.is_active}',
                             actor_role='hospital', actor_id=current_user.id, actor_email=current_user.email)
            db.session.commit()
            flash(f'Doctor Dr. {doc.name} status updated.', 'info')
            return redirect(url_for('hospital.staff'))

        # Enforce subscription max_doctors limit if subscribed; unverified/unsubscribed hospitals allow max 1 pending/staff
        active_sub = hospital.active_subscription
        max_docs = active_sub.plan.max_doctors if active_sub and active_sub.plan else 1
        current_active_docs = sum(1 for d in doctors if d.is_active)
        if current_active_docs >= max_docs:
            flash(f'Doctor limit reached ({current_active_docs}/{max_docs}) for your current subscription tier. Upgrade your plan in Subscription & Billing to add more doctors.', 'warning')
            return redirect(url_for('hospital.staff'))

        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower()
        raw_phone = request.form.get('phone', '').strip()
        phone, phone_err = normalize_phone_number(raw_phone)
        reg_id = request.form.get('registration_id', '').strip()
        specialization = request.form.get('specialization', 'Pediatrician').strip()
        qualification = request.form.get('qualification', 'MBBS, DCH').strip()
        password = request.form.get('password', '')

        if not all([name, email, reg_id, password]) or phone_err or len(password) < 8:
            flash(phone_err or 'Provide valid doctor details and password (min 8 characters).', 'danger')
            return redirect(url_for('hospital.staff'))

        if Doctor.query.filter(db.func.lower(Doctor.email) == email).first() or Doctor.query.filter_by(registration_id=reg_id).first():
            flash('A doctor with this email or registration ID already exists.', 'warning')
            return redirect(url_for('hospital.staff'))

        doc = Doctor(
            name=name,
            email=email,
            phone=phone,
            registration_id=reg_id,
            hospital_name=hospital.name,
            hospital_id=hospital.id,
            hospital_location=f"{hospital.location}, {hospital.city or hospital.village}",
            specialization=specialization,
            qualification=qualification,
            hospital_approval_status='Approved',
            is_active=True
        )
        doc.set_password(password)
        db.session.add(doc)
        db.session.flush()
        record_audit_log('hospital_doctor_added', 'doctor', doc.id,
                         f'Added Dr. {name} ({reg_id}) to {hospital.name}',
                         actor_role='hospital', actor_id=current_user.id, actor_email=current_user.email)
        db.session.commit()
        flash(f'Doctor Dr. {name} added to {hospital.name}.', 'success')
        return redirect(url_for('hospital.staff'))

    return render_template('hospital/staff.html', hospital=hospital, doctors=doctors, active_sub=hospital.active_subscription)


@hospital_bp.route('/hospital/inventory', methods=['GET', 'POST'])
def inventory():
    hospital = Hospital.query.get_or_404(current_user.hospital_id)
    if request.method == 'POST':
        vaccine_id = request.form.get('vaccine_id', type=int)
        manufacturer = request.form.get('manufacturer', '').strip()
        batch_number = request.form.get('batch_number', '').strip()
        available_qty = request.form.get('available_quantity', type=int)
        expiry_str = request.form.get('expiry_date', '').strip()
        received_str = request.form.get('received_date', '').strip()
        verification_status = request.form.get('verification_status', 'Verified')
        notes = request.form.get('notes', '').strip()

        if not vaccine_id or not Vaccine.query.get(vaccine_id):
            flash('Select a valid vaccine.', 'danger')
            return redirect(url_for('hospital.inventory'))
        try:
            expiry_dt = datetime.strptime(expiry_str, '%Y-%m-%d').date()
            received_dt = datetime.strptime(received_str, '%Y-%m-%d').date() if received_str else date.today()
            add_or_update_batch(
                hospital_id=hospital.id,
                vaccine_id=vaccine_id,
                manufacturer=manufacturer,
                batch_number=batch_number,
                new_available_qty=available_qty,
                expiry_date=expiry_dt,
                received_date=received_dt,
                actor_role='hospital',
                actor_id=current_user.id,
                actor_name=current_user.name,
                verification_status=verification_status if verification_status in ('Verified', 'Unverified') else 'Verified',
                notes=notes
            )
            db.session.commit()
            flash(f'Batch {batch_number} saved and stock movement logged.', 'success')
        except (ValueError, TypeError) as exc:
            db.session.rollback()
            flash(str(exc), 'danger')
        return redirect(url_for('hospital.inventory'))

    batches = InventoryBatch.query.filter_by(hospital_id=hospital.id).order_by(InventoryBatch.expiry_date.asc()).all()
    movements = StockMovement.query.filter_by(hospital_id=hospital.id).order_by(StockMovement.created_at.desc()).limit(50).all()
    vaccines = Vaccine.query.order_by(Vaccine.age_days.asc()).all()
    stale_days = current_app.config.get('STOCK_STALE_DAYS', 7)
    return render_template(
        'hospital/inventory.html',
        hospital=hospital,
        batches=batches,
        movements=movements,
        vaccines=vaccines,
        stale_days=stale_days,
        today=date.today().isoformat()
    )


@hospital_bp.route('/hospital/appointments')
def appointments():
    hospital = Hospital.query.get_or_404(current_user.hospital_id)
    appts = Appointment.query.filter_by(hospital_id=hospital.id).order_by(Appointment.appointment_date.asc(), Appointment.created_at.desc()).all()
    doctors = Doctor.query.filter_by(hospital_id=hospital.id, is_active=True).all()
    availability = get_vaccine_availability_summary(hospital.id)
    return render_template('hospital/appointments.html', hospital=hospital, appointments=appts, doctors=doctors, availability=availability)


@hospital_bp.route('/hospital/appointment/<int:appointment_id>/confirm', methods=['POST'])
def confirm_appointment(appointment_id):
    hospital = Hospital.query.get_or_404(current_user.hospital_id)
    appt = Appointment.query.filter_by(id=appointment_id, hospital_id=hospital.id).first_or_404()
    if appt.status != 'Requested':
        flash('Only requested appointments can be confirmed.', 'warning')
        return redirect(url_for('hospital.appointments'))
    if not hospital.is_verified:
        flash('Hospital must be Verified by Admin before confirming appointments.', 'danger')
        return redirect(url_for('hospital.appointments'))

    doctor_id = request.form.get('doctor_id', type=int)
    if doctor_id:
        doc = Doctor.query.filter_by(id=doctor_id, hospital_id=hospital.id, is_active=True).first()
        if not doc:
            flash('Invalid doctor assignment for this hospital.', 'danger')
            return redirect(url_for('hospital.appointments'))
        appt.doctor_id = doc.id

    try:
        batch = reserve_dose_for_appointment(appt, 'hospital', current_user.id, current_user.name)
        appt.status = 'Confirmed'
        appt.confirmed_at = datetime.utcnow()
        appt.hospital_remarks = request.form.get('hospital_remarks', '').strip() or 'Confirmed with reserved vaccine dose.'
        db.session.add(Notification(
            parent_id=appt.parent_id,
            title='Appointment Confirmed',
            message=f'Your appointment for {appt.child.name} ({appt.vaccine.name}) at {hospital.name} on {appt.appointment_date:%d %b %Y} ({appt.time_slot}) is confirmed.',
            notification_type='Appointment'
        ))
        record_audit_log(
            'appointment_confirmed',
            'appointment',
            appt.id,
            f'Confirmed at {hospital.name}, reserved 1 dose from batch {batch.batch_number}',
            actor_role='hospital',
            actor_id=current_user.id,
            actor_email=current_user.email
        )
        db.session.commit()
        dispatch_sms(appt.parent.phone, f'Appointment confirmed for {appt.child.name} ({appt.vaccine.name}) at {hospital.name} on {appt.appointment_date:%d %b %Y}.', parent_id=appt.parent_id, notification_type='Appointment')
        flash(f'Appointment #{appt.id} confirmed and 1 dose reserved from batch {batch.batch_number}.', 'success')
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), 'danger')
    return redirect(url_for('hospital.appointments'))


@hospital_bp.route('/hospital/appointment/<int:appointment_id>/reject', methods=['POST'])
def reject_appointment(appointment_id):
    hospital = Hospital.query.get_or_404(current_user.hospital_id)
    appt = Appointment.query.filter_by(id=appointment_id, hospital_id=hospital.id).first_or_404()
    if appt.status not in ('Requested', 'Confirmed'):
        flash('This appointment cannot be rejected/cancelled.', 'warning')
        return redirect(url_for('hospital.appointments'))

    reason = request.form.get('hospital_remarks', '').strip() or 'Unable to accommodate slot or stock.'
    release_dose_for_appointment(appt, 'hospital', current_user.id, current_user.name, reason=f'Rejected: {reason}')
    appt.status = 'Rejected'
    appt.hospital_remarks = reason
    db.session.add(Notification(
        parent_id=appt.parent_id,
        title='Appointment Update',
        message=f'Appointment for {appt.child.name} ({appt.vaccine.name}) at {hospital.name} was declined. Reason: {reason}',
        notification_type='Appointment'
    ))
    record_audit_log(
        'appointment_rejected',
        'appointment',
        appt.id,
        f'Rejected at {hospital.name}: {reason}',
        actor_role='hospital',
        actor_id=current_user.id,
        actor_email=current_user.email
    )
    db.session.commit()
    flash('Appointment rejected and any reserved stock released.', 'info')
    return redirect(url_for('hospital.appointments'))


@hospital_bp.route('/hospital/subscription')
def subscription():
    ensure_subscription_plans()
    sync_expired_subscriptions()
    hospital = Hospital.query.get_or_404(current_user.hospital_id)
    plans = SubscriptionPlan.query.filter_by(is_active=True).order_by(SubscriptionPlan.price_inr.asc()).all()
    parsed_plans = []
    for p in plans:
        try:
            benefits = json.loads(p.benefits_json)
        except Exception:
            benefits = []
        parsed_plans.append({'plan': p, 'benefits': benefits})
    transactions = PaymentTransaction.query.filter_by(hospital_id=hospital.id).order_by(PaymentTransaction.created_at.desc()).all()
    invoices = Invoice.query.filter_by(hospital_id=hospital.id).order_by(Invoice.issued_at.desc()).all()
    gateway = get_gateway_status()
    return render_template(
        'hospital/subscription.html',
        hospital=hospital,
        active_sub=hospital.active_subscription,
        plans=parsed_plans,
        transactions=transactions,
        invoices=invoices,
        gateway=gateway
    )


@hospital_bp.route('/hospital/subscription/create-order', methods=['POST'])
def create_subscription_order():
    ensure_subscription_plans()
    hospital = Hospital.query.get_or_404(current_user.hospital_id)
    data = request.get_json(silent=True) or request.form
    plan_code = str(data.get('plan_code', '')).strip().lower()
    idem_key = str(data.get('idempotency_key', '')).strip() or None
    plan = SubscriptionPlan.query.filter_by(code=plan_code, is_active=True).first()
    if not plan:
        return jsonify({'status': 'error', 'message': 'Invalid subscription plan selected.'}), 400

    txn, err = create_razorpay_order(hospital, plan, idempotency_key=idem_key)
    if err or not txn:
        return jsonify({'status': 'error', 'message': err or 'Unable to create order.'}), 503

    gateway = get_gateway_status()
    return jsonify({
        'status': 'success',
        'order_id': txn.razorpay_order_id,
        'amount_paise': txn.amount_paise,
        'currency': txn.currency,
        'key_id': gateway['key_id'],
        'mode': gateway['mode'],
        'plan_name': plan.name,
        'hospital_name': hospital.name,
        'email': current_user.email,
        'phone': current_user.phone
    })


@hospital_bp.route('/hospital/subscription/verify-payment', methods=['POST'])
def verify_subscription_payment():
    hospital = Hospital.query.get_or_404(current_user.hospital_id)
    data = request.get_json(silent=True) or request.form
    order_id = str(data.get('razorpay_order_id', '')).strip()
    payment_id = str(data.get('razorpay_payment_id', '')).strip()
    signature = str(data.get('razorpay_signature', '')).strip()

    txn = PaymentTransaction.query.filter_by(razorpay_order_id=order_id, hospital_id=hospital.id).first()
    if not txn:
        return jsonify({'status': 'error', 'message': 'Payment order not found for this hospital.'}), 404

    if txn.status == 'Paid':
        return jsonify({
            'status': 'success',
            'message': 'Payment already verified.',
            'invoice_id': txn.invoice.id if txn.invoice else None
        })

    if not verify_razorpay_signature(order_id, payment_id, signature):
        record_failed_payment(order_id, payment_id=payment_id, reason='Invalid Razorpay payment signature')
        return jsonify({'status': 'error', 'message': 'Payment signature verification failed. Subscription was not activated.'}), 400

    try:
        sub, inv = activate_subscription_from_payment(txn, payment_id, signature=signature, verified_via='signature')
        return jsonify({
            'status': 'success',
            'message': f'{sub.plan.name} subscription activated! Invoice {inv.invoice_number} generated.',
            'invoice_id': inv.id
        })
    except ValueError as exc:
        return jsonify({'status': 'error', 'message': str(exc)}), 409


@hospital_bp.route('/hospital/subscription/record-failure', methods=['POST'])
def record_subscription_failure():
    hospital = Hospital.query.get_or_404(current_user.hospital_id)
    data = request.get_json(silent=True) or {}
    order_id = str(data.get('razorpay_order_id', '')).strip()
    payment_id = str(data.get('razorpay_payment_id', '')).strip() or None
    reason = str(data.get('reason', 'Checkout cancelled or payment failed')).strip()
    txn = PaymentTransaction.query.filter_by(razorpay_order_id=order_id, hospital_id=hospital.id).first()
    if txn:
        record_failed_payment(order_id, payment_id=payment_id, reason=reason)
    return jsonify({'status': 'recorded'})


@hospital_bp.route('/hospital/subscription/cancel', methods=['POST'])
def cancel_subscription():
    hospital = Hospital.query.get_or_404(current_user.hospital_id)
    sub = hospital.active_subscription
    if not sub:
        flash('No active subscription found to cancel.', 'warning')
        return redirect(url_for('hospital.subscription'))
    sub.status = 'Cancelled'
    sub.auto_renew = False
    hospital.subscription_status = 'Cancelled'
    hospital.subscription_plan = 'None'
    record_audit_log(
        'subscription_cancelled',
        'hospital_subscription',
        sub.id,
        f'{hospital.name} cancelled subscription #{sub.id}',
        actor_role='hospital',
        actor_id=current_user.id,
        actor_email=current_user.email
    )
    db.session.commit()
    flash('Subscription cancelled. Paid plan benefits have been deactivated.', 'info')
    return redirect(url_for('hospital.subscription'))


@hospital_bp.route('/hospital/invoice/<int:invoice_id>')
def view_invoice(invoice_id):
    invoice = Invoice.query.filter_by(id=invoice_id, hospital_id=current_user.hospital_id).first_or_404()
    hospital = Hospital.query.get_or_404(current_user.hospital_id)
    return render_template('hospital/invoice.html', invoice=invoice, hospital=hospital)


@hospital_bp.route('/webhooks/razorpay', methods=['POST'])
def razorpay_webhook():
    """
    Server-to-server Razorpay webhook handler.
    Authenticated via X-Razorpay-Signature HMAC-SHA256 and guarded by WebhookEvent idempotency.
    """
    raw_body = request.get_data() or b''
    sig = request.headers.get('X-Razorpay-Signature', '')
    if not verify_webhook_signature(raw_body, sig):
        record_audit_log('webhook_invalid_signature', 'webhook', None, 'Rejected Razorpay webhook with invalid signature', actor_role='system', commit=True)
        return jsonify({'status': 'error', 'message': 'Invalid webhook signature'}), 400

    try:
        payload = json.loads(raw_body.decode('utf-8'))
    except Exception:
        return jsonify({'status': 'error', 'message': 'Malformed JSON payload'}), 400

    event_id = request.headers.get('X-Razorpay-Event-Id') or payload.get('id') or f"evt_{hash(raw_body)}"
    event_type = payload.get('event', 'unknown')

    if WebhookEvent.query.filter_by(event_id=str(event_id)).first():
        return jsonify({'status': 'ok', 'message': 'Duplicate webhook event ignored'})

    db.session.add(WebhookEvent(
        event_id=str(event_id),
        event_type=str(event_type),
        signature_valid=True,
        payload_json=raw_body.decode('utf-8', errors='replace')[:8000]
    ))

    pay_entity = payload.get('payload', {}).get('payment', {}).get('entity', {})
    order_id = pay_entity.get('order_id')
    payment_id = pay_entity.get('id')

    if event_type in ('payment.captured', 'order.paid') and order_id:
        txn = PaymentTransaction.query.filter_by(razorpay_order_id=order_id).first()
        if txn and txn.status != 'Paid':
            activate_subscription_from_payment(txn, payment_id, verified_via='webhook')
            return jsonify({'status': 'ok', 'message': 'Subscription activated via webhook'})
    elif event_type == 'payment.failed' and order_id:
        reason = pay_entity.get('error_description') or 'Gateway reported payment.failed'
        record_failed_payment(order_id, payment_id=payment_id, reason=reason)
        return jsonify({'status': 'ok', 'message': 'Payment failure recorded'})

    db.session.commit()
    return jsonify({'status': 'ok'})
