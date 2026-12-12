import getpass
import os
import hmac
import secrets
import shutil
import click
from dotenv import load_dotenv
load_dotenv(override=True)  # Load local .env settings before Config is imported.
from datetime import datetime
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify
from flask_login import LoginManager
from sqlalchemy import inspect, text
from config import Config
from models import (
    db, Admin, Parent, Hospital, HospitalStaff, Doctor, Vaccine,
    HospitalInventory, InventoryBatch, StockMovement, Appointment,
    VaccinationRecord, RescheduleRequest, Child, GrowthRecord, QRCodeCard,
    Notification, MotherDietPlan, MedicalRecommendation, SmsDelivery,
    RescheduleSlotSeat, AuditLog, PilotInquiry, SubscriptionPlan,
    HospitalSubscription, PaymentTransaction, Invoice, WebhookEvent,
    VerificationDocument, HospitalIssueReport
)
from utils import record_audit_log
from services.sms_service import normalize_phone_number
from services.payment_service import ensure_subscription_plans, sync_expired_subscriptions, check_and_send_renewal_reminders


def _ensure_schema_columns():
    """Safely add new columns to existing SQLite/PostgreSQL tables without destructive migrations."""
    inspector = inspect(db.engine)
    existing_tables = set(inspector.get_table_names())
    alter_statements = []

    def add_col(table, col, ddl):
        if table in existing_tables:
            cols = {c['name'] for c in inspector.get_columns(table)}
            if col not in cols:
                alter_statements.append(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

    add_col('parents', 'consent_accepted', 'BOOLEAN DEFAULT 1')
    add_col('parents', 'consent_at', 'DATETIME')

    add_col('hospitals', 'city', "VARCHAR(100) DEFAULT ''")
    add_col('hospitals', 'official_email', 'VARCHAR(120)')
    add_col('hospitals', 'services_offered', "TEXT DEFAULT 'Child Immunization & Pediatric Care'")
    add_col('hospitals', 'license_number', 'VARCHAR(100)')
    add_col('hospitals', 'registration_doc_path', 'VARCHAR(255)')
    add_col('hospitals', 'verification_status', "VARCHAR(40) DEFAULT 'Pending Verification'")
    add_col('hospitals', 'last_verified_at', 'DATETIME')
    add_col('hospitals', 'verified_by_admin_id', 'INTEGER')
    add_col('hospitals', 'verification_notes', 'TEXT')
    add_col('hospitals', 'subscription_plan', "VARCHAR(30) DEFAULT 'None'")
    add_col('hospitals', 'subscription_status', "VARCHAR(30) DEFAULT 'Inactive'")

    add_col('doctors', 'qualification', "VARCHAR(120) DEFAULT 'MBBS, DCH / MD'")
    add_col('doctors', 'available_days', "VARCHAR(120) DEFAULT 'Mon - Sat'")
    add_col('doctors', 'time_slots', "VARCHAR(120) DEFAULT '9:00 AM - 5:00 PM'")
    add_col('doctors', 'hospital_approval_status', "VARCHAR(30) DEFAULT 'Approved'")

    add_col('vaccines', 'route', "VARCHAR(100) DEFAULT 'As per UIP guidelines'")
    add_col('vaccines', 'schedule_version', "VARCHAR(30) DEFAULT 'UIP-India-2026.1'")

    add_col('vaccination_records', 'hospital_id', 'INTEGER')
    add_col('vaccination_records', 'batch_number', 'VARCHAR(80)')

    add_col('notifications', 'hospital_id', 'INTEGER')

    if alter_statements:
        with db.engine.begin() as conn:
            for stmt in alter_statements:
                conn.execute(text(stmt))

    # Drop legacy location coordinates & clear legacy Admin_Granted status if upgrading an existing DB
    hosp_cols = {c['name'] for c in inspector.get_columns('hospitals')} if 'hospitals' in inspector.get_table_names() else set()
    cleanup_statements = []
    for legacy_col in ('latitude', 'longitude'):
        if legacy_col in hosp_cols:
            cleanup_statements.append(f'ALTER TABLE hospitals DROP COLUMN {legacy_col}')
    if 'hospitals' in inspector.get_table_names():
        cleanup_statements.append("UPDATE hospitals SET subscription_status='Inactive', subscription_plan='None' WHERE subscription_status='Admin_Granted'")
    if 'hospital_subscriptions' in inspector.get_table_names():
        cleanup_statements.append("DELETE FROM hospital_subscriptions WHERE status='Admin_Granted'")
    if {'reschedule_slot_seats', 'reschedule_requests'}.issubset(existing_tables):
        cleanup_statements.append(
            "DELETE FROM reschedule_slot_seats WHERE request_id NOT IN "
            "(SELECT id FROM reschedule_requests WHERE status IN ('Pending', 'Approved'))"
        )
    if cleanup_statements:
        with db.engine.begin() as conn:
            for stmt in cleanup_statements:
                try:
                    conn.execute(text(stmt))
                except Exception:
                    pass


def generate_csrf_token():
    """Return a per-session CSRF token, creating one if absent."""
    token = session.get('_csrf_token')
    if not token:
        token = secrets.token_urlsafe(32)
        session['_csrf_token'] = token
    return token


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_object(Config)
    if os.environ.get('PYTEST_CURRENT_TEST'):
        app.config['TESTING'] = True
    if test_config:
        app.config.update(test_config)

    if app.config.get('TESTING') and not (test_config and 'SQLALCHEMY_DATABASE_URI' in test_config):
        app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///:memory:'

    # Ensure required directories exist
    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
    os.makedirs(app.config['QR_FOLDER'], exist_ok=True)
    os.makedirs(app.config['PDF_FOLDER'], exist_ok=True)
    os.makedirs(app.config['BACKUP_FOLDER'], exist_ok=True)
    if app.config.get('SQLITE_PATH'):
        os.makedirs(os.path.dirname(app.config['SQLITE_PATH']), exist_ok=True)

    db.init_app(app)

    # Initialize Flask-Login
    login_manager = LoginManager()
    login_manager.login_view = 'auth.login'
    login_manager.login_message_category = 'warning'
    login_manager.init_app(app)

    @login_manager.unauthorized_handler
    def handle_unauthorized():
        if request.path.startswith('/hospital'):
            if request.is_json or request.path.startswith('/hospital/subscription/'):
                return jsonify({'status': 'error', 'message': 'Hospital representative login required.'}), 401
            flash('Please sign in with your hospital representative account to continue.', 'warning')
            return redirect(url_for('hospital.login', next=request.full_path.rstrip('?')))
        if request.path.startswith('/doctor'):
            flash('Please sign in with your doctor account to continue.', 'warning')
            return redirect(url_for('auth.doctor_login'))
        if request.path.startswith('/admin'):
            flash('Please sign in with your administrator account to continue.', 'warning')
            return redirect(url_for('auth.admin_login'))
        flash('Please log in to access this page.', 'warning')
        return redirect(url_for('auth.login', next=request.full_path.rstrip('?')))

    @login_manager.user_loader
    def load_user(user_id):
        if not user_id:
            return None
        try:
            role, id_num = user_id.split('_', 1)
            id_num = int(id_num)
            if role == 'parent':
                return db.session.get(Parent, id_num)
            elif role == 'doctor':
                return db.session.get(Doctor, id_num)
            elif role == 'hospital':
                return db.session.get(HospitalStaff, id_num)
            elif role == 'admin':
                return db.session.get(Admin, id_num)
        except Exception:
            return None
        return None

    # Session & CSRF protection for state-changing requests
    @app.before_request
    def protect_csrf_and_session():
        session.permanent = True
        if request.path == '/webhooks/razorpay':
            return None  # Authenticated via X-Razorpay-Signature HMAC
        if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            if app.config.get('WTF_CSRF_ENABLED', True) and not app.config.get('TESTING'):
                expected = session.get('_csrf_token')
                submitted = (
                    request.form.get('csrf_token')
                    or request.headers.get('X-CSRFToken')
                )
                if not expected or not submitted or not hmac.compare_digest(str(expected), str(submitted)):
                    if request.is_json or request.path.startswith('/api/') or request.path.startswith('/hospital/subscription/'):
                        return jsonify({'status': 'error', 'message': 'Invalid or expired security token. Please refresh the page.'}), 400
                    flash('Your session form token expired. Please try submitting again.', 'warning')
                    return redirect(request.referrer or url_for('index'))

    @app.after_request
    def apply_security_headers(response):
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
        response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        return response

    # Register Blueprints
    from routes.auth import auth_bp
    from routes.parent import parent_bp
    from routes.doctor import doctor_bp
    from routes.hospital import hospital_bp
    from routes.admin import admin_bp
    from routes.qr import qr_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(parent_bp)
    app.register_blueprint(doctor_bp)
    app.register_blueprint(hospital_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(qr_bp)

    @app.context_processor
    def utility_processor():
        return dict(hasattr=hasattr, getattr=getattr, csrf_token=generate_csrf_token)

    # Landing Page & Public Routes
    @app.route('/')
    def index():
        total_children = Child.query.count()
        total_vaccines_done = VaccinationRecord.query.filter_by(status='Completed').count()
        upcoming_vaccines = VaccinationRecord.query.filter_by(status='Upcoming').count()
        doctors_count = Doctor.query.filter_by(is_active=True).count()
        verified_hospitals_count = Hospital.query.filter_by(verification_status='Verified').count()

        vaccines = Vaccine.query.order_by(Vaccine.age_days.asc()).all()
        hospitals = Hospital.query.filter_by(verification_status='Verified').limit(4).all()

        return render_template(
            'index.html',
            total_children=total_children,
            total_vaccines_done=total_vaccines_done,
            upcoming_vaccines=upcoming_vaccines,
            doctors_count=doctors_count,
            hospitals_count=verified_hospitals_count,
            vaccines=vaccines,
            hospitals=hospitals
        )

    @app.route('/pricing', methods=['GET', 'POST'])
    def pricing():
        """Institutional Subscription Plans & Onboarding Inquiry (links hospitals to Razorpay checkout)."""
        ensure_subscription_plans()
        plans = SubscriptionPlan.query.filter_by(is_active=True).order_by(SubscriptionPlan.price_inr.asc()).all()
        if request.method == 'POST':
            org_name = request.form.get('organization_name', '').strip()
            org_type = request.form.get('organization_type', 'Hospital').strip()
            contact_name = request.form.get('contact_name', '').strip()
            email = request.form.get('email', '').strip().lower()
            raw_phone = request.form.get('phone', '').strip()
            phone, phone_err = normalize_phone_number(raw_phone)
            city = request.form.get('city', '').strip()
            selected_plan = request.form.get('selected_plan', 'Standard').strip()
            notes = request.form.get('notes', '').strip()

            if not all([org_name, contact_name, email, city]) or phone_err:
                flash(phone_err or 'Please complete all required organization contact details.', 'danger')
                return render_template('public/pricing.html', form_data=request.form, plans=plans)

            inquiry = PilotInquiry(
                organization_name=org_name,
                organization_type=org_type,
                contact_name=contact_name,
                email=email,
                phone=phone,
                city=city,
                selected_plan=selected_plan,
                notes=notes,
                status='New'
            )
            db.session.add(inquiry)
            record_audit_log(
                action='pilot_inquiry_submitted',
                target_type='pilot_inquiry',
                details=f'{org_name} ({selected_plan}) from {city}',
                actor_role='anonymous',
                actor_email=email
            )
            db.session.commit()
            flash(f'Onboarding inquiry received for {org_name}. You may also register your hospital directly at /hospital/register.', 'success')
            return redirect(url_for('pricing'))

        return render_template('public/pricing.html', plans=plans)

    @app.route('/privacy')
    def privacy():
        return render_template('public/privacy.html')

    # Initialize schema and reference-only catalogs (never creates demo accounts or fake hospitals)
    with app.app_context():
        db.create_all()
        _ensure_schema_columns()
        seed_reference_data()

    # Protected CLI commands
    @app.cli.command('create-admin')
    @click.option('--email', envvar='ADMIN_EMAIL', prompt='Admin email')
    @click.option('--name', envvar='ADMIN_NAME', default='Platform Administrator', show_default=True)
    @click.option('--password', envvar='ADMIN_INITIAL_PASSWORD', default=None)
    def create_admin_cmd(email, name, password):
        """Create an administrator account securely without hardcoded source credentials."""
        email = email.strip().lower()
        if not password:
            password = getpass.getpass('Initial admin password (min 10 chars): ')
            confirm = getpass.getpass('Confirm admin password: ')
            if password != confirm:
                raise click.ClickException('Passwords do not match.')
        if len(password) < 10:
            raise click.ClickException('Admin password must be at least 10 characters long.')
        if Admin.query.filter(db.func.lower(Admin.email) == email).first():
            raise click.ClickException(f'Admin with email {email} already exists.')
        admin = Admin(name=name.strip(), email=email)
        admin.set_password(password)
        db.session.add(admin)
        record_audit_log('admin_cli_created', 'admin', None, f'Created admin {email} via CLI', actor_role='system')
        db.session.commit()
        click.echo(f'Administrator account created securely for {email}.')

    @app.cli.command('check-expirations')
    def check_expirations_cmd():
        """Expire elapsed hospital subscriptions and queue renewal reminders."""
        expired = sync_expired_subscriptions()
        reminded = check_and_send_renewal_reminders()
        click.echo(f'Expired subscriptions updated: {expired}; renewal reminders sent: {reminded}.')

    @app.cli.command('backup-db')
    def backup_db_cmd():
        """Create a local SQLite database snapshot inside backups/."""
        sqlite_path = app.config.get('SQLITE_PATH')
        if not sqlite_path or not os.path.exists(sqlite_path):
            raise click.ClickException('SQLite database file not found; use pg_dump for PostgreSQL backups.')
        os.makedirs(app.config['BACKUP_FOLDER'], exist_ok=True)
        stamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
        dest = os.path.join(app.config['BACKUP_FOLDER'], f'kidbloom_cli_backup_{stamp}.db')
        shutil.copy2(sqlite_path, dest)
        click.echo(f'Database backup saved to {dest}')

    return app


def seed_reference_data():
    """
    Seed ONLY official reference catalogs:
    1. National Universal Immunization Programme (UIP) vaccine schedule master list.
    2. Institutional subscription plan definitions.
    Never seeds demo users, fake hospitals, fake doctors, or fake inventory.
    """
    ensure_subscription_plans()

    if Vaccine.query.count() == 0:
        vaccines_seed = [
            Vaccine(name="BCG", dose="0.1 ml", disease_prevented="Tuberculosis (TB)", age_group="Birth", age_days=0, is_mandatory=True, govt_cost=0.0, private_cost=350.0, route="Intradermal (Left upper arm)", schedule_version="UIP-India-2026.1", description="Single dose given at birth or as early as possible."),
            Vaccine(name="OPV 0", dose="2 drops", disease_prevented="Poliomyelitis (Polio)", age_group="Birth", age_days=0, is_mandatory=True, govt_cost=0.0, private_cost=150.0, route="Oral (2 drops)", schedule_version="UIP-India-2026.1", description="Oral polio vaccine dose at birth."),
            Vaccine(name="Hepatitis B-1", dose="0.5 ml", disease_prevented="Hepatitis B Virus", age_group="Birth", age_days=0, is_mandatory=True, govt_cost=0.0, private_cost=400.0, route="Intramuscular (Anterolateral mid-thigh)", schedule_version="UIP-India-2026.1", description="Given within 24 hours of birth."),
            Vaccine(name="Pentavalent 1", dose="0.5 ml", disease_prevented="Diphtheria, Pertussis, Tetanus, HepB, Hib", age_group="6 Weeks", age_days=42, is_mandatory=True, govt_cost=0.0, private_cost=850.0, route="Intramuscular (Mid-thigh)", schedule_version="UIP-India-2026.1", description="First primary combination vaccine dose."),
            Vaccine(name="OPV 1", dose="2 drops", disease_prevented="Polio", age_group="6 Weeks", age_days=42, is_mandatory=True, govt_cost=0.0, private_cost=150.0, route="Oral (2 drops)", schedule_version="UIP-India-2026.1", description="First oral polio dose."),
            Vaccine(name="Rotavirus 1", dose="5 drops", disease_prevented="Rotavirus Diarrhea", age_group="6 Weeks", age_days=42, is_mandatory=True, govt_cost=0.0, private_cost=1200.0, route="Oral (5 drops)", schedule_version="UIP-India-2026.1", description="Oral drops preventing severe infantile diarrhea."),
            Vaccine(name="Pentavalent 2", dose="0.5 ml", disease_prevented="Diphtheria, Pertussis, Tetanus, HepB, Hib", age_group="10 Weeks", age_days=70, is_mandatory=True, govt_cost=0.0, private_cost=850.0, route="Intramuscular (Mid-thigh)", schedule_version="UIP-India-2026.1", description="Second primary combination vaccine dose."),
            Vaccine(name="OPV 2", dose="2 drops", disease_prevented="Polio", age_group="10 Weeks", age_days=70, is_mandatory=True, govt_cost=0.0, private_cost=150.0, route="Oral (2 drops)", schedule_version="UIP-India-2026.1", description="Second oral polio dose."),
            Vaccine(name="Pentavalent 3", dose="0.5 ml", disease_prevented="Diphtheria, Pertussis, Tetanus, HepB, Hib", age_group="14 Weeks", age_days=98, is_mandatory=True, govt_cost=0.0, private_cost=850.0, route="Intramuscular (Mid-thigh)", schedule_version="UIP-India-2026.1", description="Third primary combination vaccine dose."),
            Vaccine(name="OPV 3", dose="2 drops", disease_prevented="Polio", age_group="14 Weeks", age_days=98, is_mandatory=True, govt_cost=0.0, private_cost=150.0, route="Oral (2 drops)", schedule_version="UIP-India-2026.1", description="Third oral polio dose."),
            Vaccine(name="IPV 1", dose="0.1 ml", disease_prevented="Polio (Inactivated)", age_group="14 Weeks", age_days=98, is_mandatory=True, govt_cost=0.0, private_cost=600.0, route="Intradermal (Right upper arm)", schedule_version="UIP-India-2026.1", description="Injectable polio vaccine dose."),
            Vaccine(name="Measles / MR 1", dose="0.5 ml", disease_prevented="Measles & Rubella", age_group="9 Months", age_days=270, is_mandatory=True, govt_cost=0.0, private_cost=750.0, route="Subcutaneous (Right upper arm)", schedule_version="UIP-India-2026.1", description="First MR dose."),
            Vaccine(name="JE 1", dose="0.5 ml", disease_prevented="Japanese Encephalitis", age_group="9 Months", age_days=270, is_mandatory=False, govt_cost=0.0, private_cost=900.0, route="Subcutaneous (Left upper arm)", schedule_version="UIP-India-2026.1", description="Given in endemic districts."),
            Vaccine(name="Vitamin A (1st Dose)", dose="1 ml (1 Lakh IU)", disease_prevented="Vitamin A Deficiency", age_group="9 Months", age_days=270, is_mandatory=True, govt_cost=0.0, private_cost=50.0, route="Oral (1 ml)", schedule_version="UIP-India-2026.1", description="Oral Vitamin A syrup."),
            Vaccine(name="DPT Booster 1", dose="0.5 ml", disease_prevented="Diphtheria, Tetanus, Pertussis", age_group="16-24 Months", age_days=540, is_mandatory=True, govt_cost=0.0, private_cost=650.0, route="Intramuscular (Mid-thigh)", schedule_version="UIP-India-2026.1", description="First booster dose."),
            Vaccine(name="Measles / MR 2", dose="0.5 ml", disease_prevented="Measles & Rubella", age_group="16-24 Months", age_days=540, is_mandatory=True, govt_cost=0.0, private_cost=750.0, route="Subcutaneous (Right upper arm)", schedule_version="UIP-India-2026.1", description="Second MR dose."),
            Vaccine(name="OPV Booster", dose="2 drops", disease_prevented="Polio", age_group="16-24 Months", age_days=540, is_mandatory=True, govt_cost=0.0, private_cost=150.0, route="Oral (2 drops)", schedule_version="UIP-India-2026.1", description="Booster oral polio dose."),
            Vaccine(name="DPT Booster 2", dose="0.5 ml", disease_prevented="Diphtheria, Tetanus, Pertussis", age_group="5 Years", age_days=1825, is_mandatory=True, govt_cost=0.0, private_cost=650.0, route="Intramuscular (Upper arm)", schedule_version="UIP-India-2026.1", description="Second DPT booster dose.")
        ]
        db.session.add_all(vaccines_seed)
        db.session.commit()


app = create_app()

if __name__ == '__main__':
    app.run(debug=True, port=5000)
