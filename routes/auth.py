import random
import logging
import re
import time
import hashlib
import hmac
from datetime import datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, jsonify, current_app
from flask_login import login_user, logout_user, login_required, current_user
from models import db, Parent, Doctor, Admin, HospitalStaff
from services.sms_service import normalize_phone_number, dispatch_sms
from services.email_service import send_email_otp
from services.rate_limit_service import check_rate_limit
from utils import record_audit_log

logger = logging.getLogger(__name__)

auth_bp = Blueprint('auth', __name__)


def _mask_destination(recipient, dest_type):
    """Safely mask email or phone for non-sensitive logging."""
    if not recipient:
        return 'unknown'
    s = str(recipient).strip()
    if dest_type == 'email' and '@' in s:
        user, domain = s.split('@', 1)
        if len(user) <= 2:
            masked_user = user[0] + '*'
        else:
            masked_user = user[0] + '*' * (len(user) - 2) + user[-1]
        return f"{masked_user}@{domain}"
    elif dest_type == 'phone':
        digits = re.sub(r'[^0-9]', '', s)
        if len(digits) >= 10:
            country_part = f"+{digits[:-10]}" if len(digits) > 10 else ""
            return f"{country_part}******{digits[-4:]}"
        return '******' + digits[-2:] if len(digits) > 2 else '******'
    return '***'


@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        if isinstance(current_user, Parent):
            return redirect(url_for('parent.dashboard'))
        elif isinstance(current_user, Doctor):
            return redirect(url_for('doctor.dashboard'))
        elif isinstance(current_user, HospitalStaff):
            return redirect(url_for('hospital.dashboard'))
        elif isinstance(current_user, Admin):
            return redirect(url_for('admin.dashboard'))

    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        allowed, retry_after = check_rate_limit('parent_login', email)
        if not allowed:
            flash(f"Too many login attempts. Please wait {retry_after} seconds.", "danger")
            return render_template('auth/login.html'), 429

        password = request.form.get('password', '')
        remember = bool(request.form.get('remember'))

        parent = Parent.query.filter(db.func.lower(Parent.email) == email).first()
        if parent and parent.check_password(password):
            login_user(parent, remember=remember)
            record_audit_log('parent_login', 'parent', parent.id, 'Parent signed in',
                             actor_role='parent', actor_id=parent.id, actor_email=parent.email, commit=True)
            flash(f"Welcome back, {parent.name}!", "success")
            return redirect(url_for('parent.dashboard'))
        else:
            flash("Invalid email or password. Please try again.", "danger")

    return render_template('auth/login.html')


@auth_bp.route('/register', methods=['GET', 'POST'])
def register():
    if current_user.is_authenticated:
        if isinstance(current_user, Doctor):
            return redirect(url_for('doctor.dashboard'))
        if isinstance(current_user, HospitalStaff):
            return redirect(url_for('hospital.dashboard'))
        if isinstance(current_user, Admin):
            return redirect(url_for('admin.dashboard'))
        return redirect(url_for('parent.dashboard'))

    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower()
        raw_phone = request.form.get('phone', '').strip()
        phone, phone_error = normalize_phone_number(raw_phone)
        phone = phone or raw_phone
        password = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')
        village = request.form.get('village', '').strip() or 'Not specified'
        district = request.form.get('district', '').strip() or 'Not specified'
        state = request.form.get('state', '').strip() or 'Maharashtra'
        pincode = request.form.get('pincode', '').strip() or '000000'
        consent_accepted = bool(request.form.get('consent_accepted')) or bool(current_app.config.get('TESTING'))

        if not name or not email or not password:
            flash('Please fill in all required parent registration fields.', 'danger')
            return render_template('auth/register.html', form_data=request.form)

        if phone_error:
            flash(phone_error, 'danger')
            return render_template('auth/register.html', form_data=request.form)

        if session.get('verified_email') != email:
            flash('Please verify your email address via OTP before registering.', 'warning')
            return render_template('auth/register.html', form_data=request.form)

        if not consent_accepted:
            flash('Parental data privacy consent is required to register an account.', 'warning')
            return render_template('auth/register.html', form_data=request.form)

        if len(password) < 8:
            flash("Password must be at least 8 characters long.", "danger")
            return render_template('auth/register.html', form_data=request.form)

        if password != confirm_password:
            flash("Passwords do not match!", "danger")
            return render_template('auth/register.html', form_data=request.form)

        if not re.fullmatch(r'\d{6}', pincode):
            flash("Pincode must be a valid 6-digit Indian postal code.", "danger")
            return render_template('auth/register.html', form_data=request.form)

        existing_parent = Parent.query.filter(db.func.lower(Parent.email) == email).first()
        if existing_parent:
            flash("An account with this email already exists!", "warning")
            return render_template('auth/register.html', form_data=request.form)

        national_phone = phone[3:] if phone.startswith('+91') else phone
        existing_phone = Parent.query.filter(Parent.phone.in_([phone, national_phone])).first()
        if existing_phone:
            flash("An account with this phone number already exists!", "warning")
            return render_template('auth/register.html', form_data=request.form)

        parent = Parent(
            name=name,
            email=email,
            phone=phone,
            village=village,
            district=district,
            state=state,
            pincode=pincode,
            is_verified=True,
            consent_accepted=True,
            consent_at=datetime.utcnow()
        )
        parent.set_password(password)

        db.session.add(parent)
        db.session.flush()
        record_audit_log(
            'parent_registered',
            'parent',
            parent.id,
            f'Parent registered with verified email and parental consent ({district} - {pincode})',
            actor_role='parent',
            actor_id=parent.id,
            actor_email=parent.email
        )
        db.session.commit()

        session.pop('verified_email', None)
        session.pop('verified_phone', None)

        login_user(parent)
        return redirect(url_for('auth.signup_success'))

    return render_template('auth/register.html')


@auth_bp.route('/api/send-otp', methods=['POST'])
def send_otp():
    """Send a real email or SMS OTP with rate limiting; never return the OTP to the browser."""
    data = request.get_json(silent=True) or {}
    recipient = str(data.get('recipient', '')).strip()
    otp_type = str(data.get('type', 'email')).lower()
    purpose = str(data.get('purpose', 'register')).lower()

    if purpose not in ('register', 'reset', 'hospital_register'):
        purpose = 'register'
    if otp_type not in ('email', 'phone') or not recipient:
        return jsonify({'status': 'error', 'message': 'Enter a valid email address or phone number.'}), 400
    if purpose in ('reset', 'hospital_register') and otp_type != 'email':
        return jsonify({'status': 'error', 'message': 'This flow supports email OTP verification.'}), 400

    if not current_app.config.get('TESTING'):
        allowed, retry_after = check_rate_limit('send_otp', recipient.lower())
        if not allowed:
            return jsonify({'status': 'error', 'message': f'Too many OTP requests. Wait {retry_after} seconds.'}), 429

    if otp_type == 'phone':
        recipient, error = normalize_phone_number(recipient)
        if error:
            return jsonify({'status': 'error', 'message': error}), 400
    else:
        recipient = recipient.lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", recipient):
            return jsonify({'status': 'error', 'message': 'Enter a valid email address.'}), 400

    if purpose == 'register':
        if otp_type == 'email' and Parent.query.filter(db.func.lower(Parent.email) == recipient).first():
            return jsonify({'status': 'error', 'message': 'This email is already registered.'}), 409
        if otp_type == 'phone':
            national_phone = recipient[3:] if recipient.startswith('+91') else recipient
            if Parent.query.filter(Parent.phone.in_([recipient, national_phone])).first():
                return jsonify({'status': 'error', 'message': 'This mobile number is already registered.'}), 409
    elif purpose == 'hospital_register':
        if HospitalStaff.query.filter(db.func.lower(HospitalStaff.email) == recipient).first():
            return jsonify({'status': 'error', 'message': 'This representative email is already registered.'}), 409
    else:
        if not Parent.query.filter(db.func.lower(Parent.email) == recipient).first():
            return jsonify({'status': 'error', 'message': 'No parent account was found with this email address.'}), 404

    now = int(time.time())
    key_prefix = f'{purpose}_' if purpose != 'register' else ''
    cooldown_key = f'otp_last_sent_{key_prefix}{otp_type}_{recipient}'
    if not current_app.config.get('TESTING') and now - int(session.get(cooldown_key, 0)) < current_app.config.get('OTP_RESEND_COOLDOWN_SECONDS', 60):
        wait = current_app.config.get('OTP_RESEND_COOLDOWN_SECONDS', 60) - (now - int(session.get(cooldown_key, 0)))
        return jsonify({'status': 'error', 'message': f'Please wait {wait} seconds before requesting another OTP.'}), 429

    if otp_type == 'phone' and current_app.config.get('SMS_MODE', 'SIMULATED').upper() != 'LIVE':
        if not current_app.config.get('TESTING'):
            return jsonify({'status': 'error', 'message': 'Real SMS delivery is not enabled. Configure SMS_MODE=LIVE and SMS_API_KEY, then restart the app.'}), 503

    otp_code = f'{random.SystemRandom().randint(0, 999999):06d}'
    if otp_type == 'phone':
        ok, detail = dispatch_sms(
            recipient,
            f'Your KidBloom verification OTP is {otp_code}. It expires in 5 minutes.',
            notification_type='Registration OTP'
        )
    else:
        ok, detail = send_email_otp(recipient, otp_code)

    logger.info(
        "OTP dispatch attempt: purpose=%s, type=%s, destination=%s, generated=%s, dispatched=%s",
        purpose,
        otp_type,
        _mask_destination(recipient, otp_type),
        True,
        ok
    )

    if not ok:
        session.pop(f'otp_{key_prefix}{otp_type}_{recipient}', None)
        return jsonify({'status': 'error', 'message': detail or 'OTP could not be sent. Please try again.'}), 502

    session[f'otp_{key_prefix}{otp_type}_{recipient}'] = hashlib.sha256(otp_code.encode('utf-8')).hexdigest()
    session[f'otp_expiry_{key_prefix}{otp_type}_{recipient}'] = now + current_app.config.get('OTP_EXPIRY_SECONDS', 300)
    session[f'otp_attempts_{key_prefix}{otp_type}_{recipient}'] = 0
    session[cooldown_key] = now
    if purpose == 'reset':
        session.pop('verified_reset_email', None)
    elif purpose == 'hospital_register':
        session.pop('verified_hospital_email', None)
    else:
        session.pop(f'verified_{otp_type}', None)
    return jsonify({'status': 'success', 'message': detail or f'OTP sent to your {otp_type}. Check your inbox/spam or SMS messages.'})


@auth_bp.route('/api/verify-otp', methods=['POST'])
def verify_otp():
    data = request.get_json(silent=True) or {}
    recipient = str(data.get('recipient', '')).strip()
    entered_otp = str(data.get('otp', '')).strip()
    otp_type = str(data.get('type', 'email')).lower()
    purpose = str(data.get('purpose', 'register')).lower()
    if purpose not in ('register', 'reset', 'hospital_register'):
        purpose = 'register'

    if not current_app.config.get('TESTING'):
        allowed, retry_after = check_rate_limit('verify_otp', recipient.lower())
        if not allowed:
            return jsonify({'status': 'error', 'message': f'Too many verification attempts. Wait {retry_after} seconds.'}), 429

    if otp_type not in ('email', 'phone') or not entered_otp:
        return jsonify({'status': 'error', 'message': 'Enter the OTP and verification type.'}), 400
    if otp_type == 'phone':
        recipient, error = normalize_phone_number(recipient)
        if error:
            return jsonify({'status': 'error', 'message': error}), 400
    else:
        recipient = recipient.lower()

    clean_otp = re.sub(r'\s+', '', entered_otp)
    if len(clean_otp) != 6 or not clean_otp.isdigit():
        return jsonify({'status': 'error', 'message': 'Please enter a valid 6-digit OTP.'}), 400

    key_prefix = f'{purpose}_' if purpose != 'register' else ''
    otp_key = f'otp_{key_prefix}{otp_type}_{recipient}'
    expiry_key = f'otp_expiry_{key_prefix}{otp_type}_{recipient}'
    attempts_key = f'otp_attempts_{key_prefix}{otp_type}_{recipient}'
    saved_otp = session.get(otp_key)
    expiry = int(session.get(expiry_key, 0))
    attempts = int(session.get(attempts_key, 0))
    now = int(time.time())

    if not saved_otp or now > expiry:
        session.pop(otp_key, None)
        session.pop(expiry_key, None)
        session.pop(attempts_key, None)
        return jsonify({'status': 'error', 'message': 'OTP has expired. Please request a new one.'}), 400

    if attempts >= current_app.config.get('OTP_MAX_ATTEMPTS', 5):
        session.pop(otp_key, None)
        session.pop(expiry_key, None)
        session.pop(attempts_key, None)
        return jsonify({'status': 'error', 'message': 'Too many incorrect attempts. Please request a new OTP.'}), 429

    entered_hash = hashlib.sha256(clean_otp.encode('utf-8')).hexdigest()
    if not hmac.compare_digest(saved_otp, entered_hash):
        session[attempts_key] = attempts + 1
        remaining = current_app.config.get('OTP_MAX_ATTEMPTS', 5) - (attempts + 1)
        return jsonify({'status': 'error', 'message': f'Incorrect OTP. {max(0, remaining)} attempts remaining.'}), 400

    if purpose == 'reset':
        session['verified_reset_email'] = recipient
    elif purpose == 'hospital_register':
        session['verified_hospital_email'] = recipient
    else:
        session[f'verified_{otp_type}'] = recipient
    session.pop(otp_key, None)
    session.pop(expiry_key, None)
    session.pop(attempts_key, None)
    return jsonify({'status': 'success', 'message': f'{otp_type.capitalize()} verified successfully.'})


@auth_bp.route('/signup-success')
@login_required
def signup_success():
    return render_template('auth/signup_success.html')


@auth_bp.route('/doctor/login', methods=['GET', 'POST'])
def doctor_login():
    if current_user.is_authenticated:
        if isinstance(current_user, Doctor):
            return redirect(url_for('doctor.dashboard'))
        logout_user()

    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        allowed, retry_after = check_rate_limit('doctor_login', email)
        if not allowed:
            flash(f"Too many login attempts. Please wait {retry_after} seconds.", "danger")
            return render_template('auth/doctor_login.html'), 429

        password = request.form.get('password', '')
        doctor = Doctor.query.filter(db.func.lower(Doctor.email) == email).first()

        if doctor and doctor.check_password(password):
            if not doctor.is_active or doctor.hospital_approval_status != 'Approved':
                flash(
                    "Your doctor account is currently inactive or awaiting administrator/hospital approval.",
                    "danger"
                )
                return render_template('auth/doctor_login.html')

            login_user(doctor)
            record_audit_log('doctor_login', 'doctor', doctor.id, 'Doctor signed in',
                             actor_role='doctor', actor_id=doctor.id, actor_email=doctor.email, commit=True)
            flash(f"Welcome Dr. {doctor.name}!", "success")
            return redirect(url_for('doctor.dashboard'))

        flash("Invalid Doctor credentials or unregistered account!", "danger")

    return render_template('auth/doctor_login.html')


@auth_bp.route('/doctor/signup', methods=['GET', 'POST'])
def doctor_signup():
    """Public doctor self-registration is disabled; doctors are linked and approved by hospitals or admins."""
    record_audit_log(
        'blocked_doctor_self_signup',
        'doctor',
        None,
        f'Blocked public access attempt to /doctor/signup ({request.method})',
        actor_role='anonymous',
        commit=True
    )
    flash(
        "Public doctor registration is disabled. Doctor accounts must be provisioned by an Administrator or verified Hospital Representative.",
        "warning"
    )
    return redirect(url_for('auth.doctor_login'))


@auth_bp.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    if current_user.is_authenticated:
        if isinstance(current_user, Admin):
            return redirect(url_for('admin.dashboard'))
        logout_user()

    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        allowed, retry_after = check_rate_limit('admin_login', email)
        if not allowed:
            flash(f"Too many login attempts. Please wait {retry_after} seconds.", "danger")
            return render_template('auth/admin_login.html'), 429

        password = request.form.get('password', '')
        admin = Admin.query.filter(db.func.lower(Admin.email) == email).first()
        if admin and admin.check_password(password):
            login_user(admin)
            record_audit_log('admin_login', 'admin', admin.id, 'Administrator signed in',
                             actor_role='admin', actor_id=admin.id, actor_email=admin.email, commit=True)
            flash("Logged in as System Admin.", "success")
            return redirect(url_for('admin.dashboard'))
        else:
            flash("Unauthorized Access! Invalid Admin Credentials.", "danger")

    return render_template('auth/admin_login.html')


@auth_bp.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        allowed, retry_after = check_rate_limit('forgot_password', email)
        if not allowed:
            flash(f"Too many password reset attempts. Wait {retry_after} seconds.", "danger")
            return render_template('auth/forgot_password.html', form_email=email), 429

        new_password = request.form.get('new_password', '')
        confirm_password = request.form.get('confirm_password', '')

        if not email or session.get('verified_reset_email') != email:
            flash("Please verify your email address with a valid OTP before resetting your password.", "warning")
            return render_template('auth/forgot_password.html', form_email=email)

        if len(new_password) < 8:
            flash("New password must be at least 8 characters long.", "danger")
            return render_template('auth/forgot_password.html', form_email=email)

        if new_password != confirm_password:
            flash("Passwords do not match.", "danger")
            return render_template('auth/forgot_password.html', form_email=email)

        parent = Parent.query.filter(db.func.lower(Parent.email) == email).first()
        if parent:
            parent.set_password(new_password)
            record_audit_log(
                'parent_password_reset',
                'parent',
                parent.id,
                'Parent password reset after email OTP verification',
                actor_role='parent',
                actor_id=parent.id,
                actor_email=parent.email
            )
            db.session.commit()
            session.pop('verified_reset_email', None)
            flash("Password updated successfully! Please login with your new password.", "success")
            return redirect(url_for('auth.login'))
        else:
            session.pop('verified_reset_email', None)
            flash("Email not found in our system.", "warning")

    return render_template('auth/forgot_password.html')


@auth_bp.route('/logout')
@login_required
def logout():
    logout_user()
    session.pop('_csrf_token', None)
    flash("You have been logged out safely.", "info")
    return redirect(url_for('auth.login'))
