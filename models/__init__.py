from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
from datetime import datetime, date, timedelta
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()


class Admin(UserMixin, db.Model):
    __tablename__ = 'admin'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False, default='System Admin')
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def get_id(self):
        return f"admin_{self.id}"


class Parent(UserMixin, db.Model):
    __tablename__ = 'parents'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    phone = db.Column(db.String(20), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    village = db.Column(db.String(100), nullable=False, default='Nerul')
    district = db.Column(db.String(100), nullable=False, default='Navi Mumbai')
    state = db.Column(db.String(100), nullable=False, default='Maharashtra')
    pincode = db.Column(db.String(10), nullable=False, default='400706')
    is_verified = db.Column(db.Boolean, default=True)
    consent_accepted = db.Column(db.Boolean, default=True)
    consent_at = db.Column(db.DateTime, default=datetime.utcnow)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    children = db.relationship('Child', backref='parent', lazy=True, cascade="all, delete-orphan")
    notifications = db.relationship('Notification', backref='parent', lazy=True, cascade="all, delete-orphan")
    diet_plans = db.relationship('MotherDietPlan', backref='parent', lazy=True, cascade="all, delete-orphan")
    medical_recommendations = db.relationship('MedicalRecommendation', backref='parent', lazy=True, cascade="all, delete-orphan")
    reschedule_requests = db.relationship('RescheduleRequest', backref='parent', lazy=True, cascade="all, delete-orphan")
    appointments = db.relationship('Appointment', backref='parent', lazy=True, cascade="all, delete-orphan")

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def get_id(self):
        return f"parent_{self.id}"


class Hospital(db.Model):
    __tablename__ = 'hospitals'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), nullable=False)
    hospital_type = db.Column(db.String(50), nullable=False, default='Government')  # Government or Private
    location = db.Column(db.String(255), nullable=False)
    village = db.Column(db.String(100), nullable=False, default='')
    city = db.Column(db.String(100), nullable=True, default='')
    district = db.Column(db.String(100), nullable=False, default='')
    pincode = db.Column(db.String(10), nullable=False, default='')
    contact_number = db.Column(db.String(20), nullable=False)
    official_email = db.Column(db.String(120), nullable=True)
    timings = db.Column(db.String(100), default='9:00 AM - 5:00 PM')
    services_offered = db.Column(db.Text, nullable=True, default='Child Immunization & Pediatric Care')

    # Institutional verification workflow fields
    license_number = db.Column(db.String(100), nullable=True)
    registration_doc_path = db.Column(db.String(255), nullable=True)
    verification_status = db.Column(db.String(40), nullable=False, default='Pending Verification')
    # Allowed: Verified, Pending Verification, Verification Expired, Rejected
    last_verified_at = db.Column(db.DateTime, nullable=True)
    verified_by_admin_id = db.Column(db.Integer, db.ForeignKey('admin.id', ondelete='SET NULL'), nullable=True)
    verification_notes = db.Column(db.Text, nullable=True)

    # Active subscription summary (driven strictly by verified Razorpay payments)
    subscription_plan = db.Column(db.String(30), nullable=False, default='None')
    subscription_status = db.Column(db.String(30), nullable=False, default='Inactive')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    doctors = db.relationship('Doctor', backref='hospital_obj', lazy=True)
    staff_members = db.relationship('HospitalStaff', backref='hospital', lazy=True, cascade="all, delete-orphan")
    inventory = db.relationship('HospitalInventory', backref='hospital', lazy=True, cascade="all, delete-orphan")
    batches = db.relationship('InventoryBatch', backref='hospital', lazy=True, cascade="all, delete-orphan")
    subscriptions = db.relationship('HospitalSubscription', backref='hospital', lazy=True, cascade="all, delete-orphan")
    transactions = db.relationship('PaymentTransaction', backref='hospital', lazy=True, cascade="all, delete-orphan")
    invoices = db.relationship('Invoice', backref='hospital', lazy=True, cascade="all, delete-orphan")
    appointments = db.relationship('Appointment', backref='hospital', lazy=True, cascade="all, delete-orphan")
    documents = db.relationship('VerificationDocument', backref='hospital', lazy=True, cascade="all, delete-orphan")
    issue_reports = db.relationship('HospitalIssueReport', backref='hospital', lazy=True, cascade="all, delete-orphan")

    @property
    def is_verified(self):
        return self.verification_status == 'Verified'

    @property
    def active_subscription(self):
        now = datetime.utcnow()
        for sub in sorted(self.subscriptions, key=lambda s: s.expires_at or datetime.min, reverse=True):
            if sub.status == 'Active' and sub.expires_at and sub.expires_at >= now:
                return sub
        return None


class HospitalStaff(UserMixin, db.Model):
    """Authorized hospital representative managing clinic verification, stock, staff, and billing."""
    __tablename__ = 'hospital_staff'
    id = db.Column(db.Integer, primary_key=True)
    hospital_id = db.Column(db.Integer, db.ForeignKey('hospitals.id', ondelete='CASCADE'), nullable=False)
    name = db.Column(db.String(120), nullable=False)
    role_title = db.Column(db.String(80), nullable=False, default='Hospital Administrator')
    email = db.Column(db.String(120), unique=True, nullable=False)
    phone = db.Column(db.String(20), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    is_email_verified = db.Column(db.Boolean, default=False)
    is_phone_verified = db.Column(db.Boolean, default=False)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def get_id(self):
        return f"hospital_{self.id}"


class Doctor(UserMixin, db.Model):
    __tablename__ = 'doctors'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    hospital_name = db.Column(db.String(150), nullable=False)
    hospital_id = db.Column(db.Integer, db.ForeignKey('hospitals.id', ondelete='SET NULL'), nullable=True)
    registration_id = db.Column(db.String(50), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    phone = db.Column(db.String(20), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    hospital_location = db.Column(db.String(255), nullable=False, default='')
    specialization = db.Column(db.String(100), default='Pediatrician / Medical Officer')
    qualification = db.Column(db.String(120), nullable=True, default='MBBS, DCH / MD')
    available_days = db.Column(db.String(120), nullable=True, default='Mon - Sat')
    time_slots = db.Column(db.String(120), nullable=True, default='9:00 AM - 5:00 PM')
    hospital_approval_status = db.Column(db.String(30), nullable=False, default='Approved')
    # Pending, Approved, Rejected
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    vaccination_records = db.relationship('VaccinationRecord', backref='doctor', lazy=True)
    appointments = db.relationship('Appointment', backref='doctor', lazy=True)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def get_id(self):
        return f"doctor_{self.id}"


class Child(db.Model):
    __tablename__ = 'children'
    id = db.Column(db.Integer, primary_key=True)
    parent_id = db.Column(db.Integer, db.ForeignKey('parents.id', ondelete='CASCADE'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    photo = db.Column(db.String(255), nullable=True, default='default_child.png')
    dob = db.Column(db.Date, nullable=False)
    gender = db.Column(db.String(10), nullable=False)
    blood_group = db.Column(db.String(10), nullable=False)
    birth_weight = db.Column(db.Float, nullable=False)  # in kg
    birth_height = db.Column(db.Float, nullable=False)  # in cm
    parent_relation = db.Column(db.String(50), default='Mother')
    birth_hospital = db.Column(db.String(150), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    vaccination_records = db.relationship('VaccinationRecord', backref='child', lazy=True, cascade="all, delete-orphan")
    growth_records = db.relationship('GrowthRecord', backref='child', lazy=True, cascade="all, delete-orphan")
    qr_card = db.relationship('QRCodeCard', backref='child', uselist=False, cascade="all, delete-orphan")
    diet_plans = db.relationship('MotherDietPlan', backref='child', lazy=True, cascade="all, delete-orphan")
    medical_recommendations = db.relationship('MedicalRecommendation', backref='child', lazy=True, cascade="all, delete-orphan")
    appointments = db.relationship('Appointment', backref='child', lazy=True, cascade="all, delete-orphan")

    @property
    def age_in_months(self):
        today = datetime.now().date()
        months = (today.year - self.dob.year) * 12 + today.month - self.dob.month
        if today.day < self.dob.day:
            months -= 1
        return max(0, months)

    @property
    def age_display(self):
        """Calculates precise age in Years, Months, and Days."""
        today = datetime.now().date()
        if self.dob > today:
            return "Invalid DOB"

        years = today.year - self.dob.year
        months = today.month - self.dob.month
        days = today.day - self.dob.day

        if days < 0:
            months -= 1
            prev_month = (today.month - 1) if today.month > 1 else 12
            prev_year = today.year if today.month > 1 else today.year - 1
            if prev_month in [1, 3, 5, 7, 8, 10, 12]:
                days += 31
            elif prev_month in [4, 6, 9, 11]:
                days += 30
            else:
                days += 29 if (prev_year % 4 == 0 and (prev_year % 100 != 0 or prev_year % 400 == 0)) else 28

        if months < 0:
            years -= 1
            months += 12

        parts = []
        if years > 0:
            parts.append(f"{years} Yr{'s' if years > 1 else ''}")
        if months > 0:
            parts.append(f"{months} Mo{'s' if months > 1 else ''}")
        parts.append(f"{days} Day{'s' if days != 1 else ''}")
        return " ".join(parts)


class Vaccine(db.Model):
    __tablename__ = 'vaccines'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    dose = db.Column(db.String(50), nullable=False)
    disease_prevented = db.Column(db.String(200), nullable=False)
    age_group = db.Column(db.String(50), nullable=False)
    age_days = db.Column(db.Integer, nullable=False, default=0)
    is_mandatory = db.Column(db.Boolean, default=True)
    govt_cost = db.Column(db.Float, default=0.0)
    private_cost = db.Column(db.Float, default=500.0)
    route = db.Column(db.String(100), nullable=True, default='As per UIP guidelines')
    schedule_version = db.Column(db.String(30), nullable=True, default='UIP-India-2026.1')
    description = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class VaccinationRecord(db.Model):
    __tablename__ = 'vaccination_records'
    id = db.Column(db.Integer, primary_key=True)
    child_id = db.Column(db.Integer, db.ForeignKey('children.id', ondelete='CASCADE'), nullable=False)
    vaccine_id = db.Column(db.Integer, db.ForeignKey('vaccines.id', ondelete='CASCADE'), nullable=False)
    due_date = db.Column(db.Date, nullable=False)
    status = db.Column(db.String(50), default='Upcoming')  # Upcoming, Completed, Missed, Pending Approval
    given_date = db.Column(db.Date, nullable=True)
    doctor_id = db.Column(db.Integer, db.ForeignKey('doctors.id', ondelete='SET NULL'), nullable=True)
    hospital_id = db.Column(db.Integer, db.ForeignKey('hospitals.id', ondelete='SET NULL'), nullable=True)
    batch_number = db.Column(db.String(80), nullable=True)
    doctor_notes = db.Column(db.Text, nullable=True)
    proof_image = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    vaccine = db.relationship('Vaccine', lazy=True)
    hospital = db.relationship('Hospital', lazy=True)
    reschedule_requests = db.relationship('RescheduleRequest', backref='vaccination_record', lazy=True, cascade="all, delete-orphan")
    appointments = db.relationship('Appointment', backref='vaccination_record', lazy=True, cascade="all, delete-orphan")


class RescheduleRequest(db.Model):
    __tablename__ = 'reschedule_requests'
    id = db.Column(db.Integer, primary_key=True)
    record_id = db.Column(db.Integer, db.ForeignKey('vaccination_records.id', ondelete='CASCADE'), nullable=False)
    child_id = db.Column(db.Integer, db.ForeignKey('children.id', ondelete='CASCADE'), nullable=False)
    parent_id = db.Column(db.Integer, db.ForeignKey('parents.id', ondelete='CASCADE'), nullable=False)
    doctor_id = db.Column(db.Integer, db.ForeignKey('doctors.id', ondelete='SET NULL'), nullable=True)
    hospital_id = db.Column(db.Integer, db.ForeignKey('hospitals.id', ondelete='SET NULL'), nullable=True)
    reason = db.Column(db.String(255), nullable=False)
    preferred_date = db.Column(db.Date, nullable=False)
    preferred_time = db.Column(db.String(50), nullable=False)
    status = db.Column(db.String(50), default='Pending')  # Pending, Approved, Rejected
    doctor_remarks = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    child = db.relationship('Child', lazy=True)
    hospital = db.relationship('Hospital', lazy=True)
    slot_seat = db.relationship('RescheduleSlotSeat', uselist=False, backref='reschedule_request', cascade='all, delete-orphan')


class GrowthRecord(db.Model):
    __tablename__ = 'growth_records'
    id = db.Column(db.Integer, primary_key=True)
    child_id = db.Column(db.Integer, db.ForeignKey('children.id', ondelete='CASCADE'), nullable=False)
    record_date = db.Column(db.Date, nullable=False, default=datetime.utcnow)
    age_months = db.Column(db.Integer, nullable=False)
    weight_kg = db.Column(db.Float, nullable=False)
    height_cm = db.Column(db.Float, nullable=False)
    head_circ_cm = db.Column(db.Float, nullable=True)
    doctor_remarks = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class HospitalInventory(db.Model):
    """Legacy summary inventory table retained for schema compatibility."""
    __tablename__ = 'hospital_inventory'
    id = db.Column(db.Integer, primary_key=True)
    hospital_id = db.Column(db.Integer, db.ForeignKey('hospitals.id', ondelete='CASCADE'), nullable=False)
    vaccine_id = db.Column(db.Integer, db.ForeignKey('vaccines.id', ondelete='CASCADE'), nullable=False)
    stock_quantity = db.Column(db.Integer, nullable=False, default=0)
    expiry_date = db.Column(db.Date, nullable=True)
    last_updated = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    vaccine = db.relationship('Vaccine', lazy=True)


class InventoryBatch(db.Model):
    """Real batch-level hospital vaccine inventory with reservation & verification tracking."""
    __tablename__ = 'inventory_batches'
    __table_args__ = (
        db.UniqueConstraint('hospital_id', 'vaccine_id', 'batch_number', name='uq_hospital_vaccine_batch'),
    )
    id = db.Column(db.Integer, primary_key=True)
    hospital_id = db.Column(db.Integer, db.ForeignKey('hospitals.id', ondelete='CASCADE'), nullable=False)
    vaccine_id = db.Column(db.Integer, db.ForeignKey('vaccines.id', ondelete='CASCADE'), nullable=False)
    manufacturer = db.Column(db.String(120), nullable=False)
    batch_number = db.Column(db.String(80), nullable=False)
    available_quantity = db.Column(db.Integer, nullable=False)  # No fake default
    reserved_quantity = db.Column(db.Integer, nullable=False, default=0)
    administered_quantity = db.Column(db.Integer, nullable=False, default=0)
    expiry_date = db.Column(db.Date, nullable=False)
    received_date = db.Column(db.Date, nullable=False, default=date.today)
    last_updated = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    updated_by_role = db.Column(db.String(30), nullable=False, default='hospital')
    updated_by_id = db.Column(db.Integer, nullable=True)
    updated_by_name = db.Column(db.String(120), nullable=True)
    verification_status = db.Column(db.String(30), nullable=False, default='Verified')
    # Verified, Unverified, Expired
    is_active = db.Column(db.Boolean, default=True)

    vaccine = db.relationship('Vaccine', lazy=True)
    movements = db.relationship('StockMovement', backref='batch', lazy=True, cascade="all, delete-orphan")
    appointments = db.relationship('Appointment', backref='batch', lazy=True)

    @property
    def is_expired(self):
        return self.expiry_date is not None and self.expiry_date < date.today()

    def is_stale(self, stale_days=7):
        if not self.last_updated:
            return True
        return (datetime.utcnow() - self.last_updated) > timedelta(days=stale_days)

    def effective_status(self, stale_days=7):
        if self.is_expired:
            return 'Expired'
        if self.verification_status != 'Verified' or self.is_stale(stale_days):
            return 'Availability not confirmed'
        if self.available_quantity <= 0:
            return 'Unavailable'
        return 'Verified Available'


class StockMovement(db.Model):
    """Append-only stock ledger recording every batch quantity mutation."""
    __tablename__ = 'stock_movements'
    id = db.Column(db.Integer, primary_key=True)
    batch_id = db.Column(db.Integer, db.ForeignKey('inventory_batches.id', ondelete='CASCADE'), nullable=False)
    hospital_id = db.Column(db.Integer, db.ForeignKey('hospitals.id', ondelete='CASCADE'), nullable=False)
    vaccine_id = db.Column(db.Integer, db.ForeignKey('vaccines.id', ondelete='CASCADE'), nullable=False)
    movement_type = db.Column(db.String(30), nullable=False)
    # Received, Adjustment, Reserved, Released, Administered, Expired
    quantity_delta = db.Column(db.Integer, nullable=False)
    balance_after = db.Column(db.Integer, nullable=False)
    actor_role = db.Column(db.String(30), nullable=False)
    actor_id = db.Column(db.Integer, nullable=True)
    actor_name = db.Column(db.String(120), nullable=True)
    reference_type = db.Column(db.String(40), nullable=True)
    reference_id = db.Column(db.Integer, nullable=True)
    notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    vaccine = db.relationship('Vaccine', lazy=True)


class Appointment(db.Model):
    """End-to-end parent vaccination booking tied to verified hospital stock reservation."""
    __tablename__ = 'appointments'
    id = db.Column(db.Integer, primary_key=True)
    child_id = db.Column(db.Integer, db.ForeignKey('children.id', ondelete='CASCADE'), nullable=False)
    parent_id = db.Column(db.Integer, db.ForeignKey('parents.id', ondelete='CASCADE'), nullable=False)
    record_id = db.Column(db.Integer, db.ForeignKey('vaccination_records.id', ondelete='CASCADE'), nullable=False)
    hospital_id = db.Column(db.Integer, db.ForeignKey('hospitals.id', ondelete='CASCADE'), nullable=False)
    doctor_id = db.Column(db.Integer, db.ForeignKey('doctors.id', ondelete='SET NULL'), nullable=True)
    vaccine_id = db.Column(db.Integer, db.ForeignKey('vaccines.id', ondelete='CASCADE'), nullable=False)
    batch_id = db.Column(db.Integer, db.ForeignKey('inventory_batches.id', ondelete='SET NULL'), nullable=True)
    appointment_date = db.Column(db.Date, nullable=False)
    time_slot = db.Column(db.String(50), nullable=False)
    status = db.Column(db.String(30), nullable=False, default='Requested')
    # Requested, Confirmed, Completed, Cancelled, Rejected, Expired
    reserved_quantity = db.Column(db.Integer, nullable=False, default=0)
    notes = db.Column(db.Text, nullable=True)
    hospital_remarks = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    confirmed_at = db.Column(db.DateTime, nullable=True)
    completed_at = db.Column(db.DateTime, nullable=True)

    vaccine = db.relationship('Vaccine', lazy=True)


class SubscriptionPlan(db.Model):
    """Reference catalog of institutional SaaS subscription plans."""
    __tablename__ = 'subscription_plans'
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(30), unique=True, nullable=False)  # basic, standard, premium
    name = db.Column(db.String(60), nullable=False)
    price_inr = db.Column(db.Integer, nullable=False)
    billing_period_days = db.Column(db.Integer, nullable=False, default=30)
    max_doctors = db.Column(db.Integer, nullable=False, default=1)
    benefits_json = db.Column(db.Text, nullable=False)
    is_active = db.Column(db.Boolean, default=True)


class HospitalSubscription(db.Model):
    """Hospital subscription lifecycle record activated only via verified Razorpay payment."""
    __tablename__ = 'hospital_subscriptions'
    id = db.Column(db.Integer, primary_key=True)
    hospital_id = db.Column(db.Integer, db.ForeignKey('hospitals.id', ondelete='CASCADE'), nullable=False)
    plan_id = db.Column(db.Integer, db.ForeignKey('subscription_plans.id', ondelete='RESTRICT'), nullable=False)
    status = db.Column(db.String(30), nullable=False, default='Pending')
    # Pending, Active, Expired, Cancelled
    starts_at = db.Column(db.DateTime, nullable=True)
    expires_at = db.Column(db.DateTime, nullable=True)
    auto_renew = db.Column(db.Boolean, default=False)
    renewal_reminder_sent_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    plan = db.relationship('SubscriptionPlan', lazy=True)
    transactions = db.relationship('PaymentTransaction', backref='subscription', lazy=True)

    @property
    def is_currently_active(self):
        return self.status == 'Active' and self.expires_at and self.expires_at >= datetime.utcnow()


class PaymentTransaction(db.Model):
    """Gateway payment order & verification record (never stores card/UPI/bank secrets)."""
    __tablename__ = 'payment_transactions'
    id = db.Column(db.Integer, primary_key=True)
    hospital_id = db.Column(db.Integer, db.ForeignKey('hospitals.id', ondelete='CASCADE'), nullable=False)
    subscription_id = db.Column(db.Integer, db.ForeignKey('hospital_subscriptions.id', ondelete='SET NULL'), nullable=True)
    plan_id = db.Column(db.Integer, db.ForeignKey('subscription_plans.id', ondelete='RESTRICT'), nullable=False)
    gateway = db.Column(db.String(30), nullable=False, default='razorpay')
    razorpay_order_id = db.Column(db.String(80), unique=True, nullable=False)
    razorpay_payment_id = db.Column(db.String(80), unique=True, nullable=True)
    razorpay_signature = db.Column(db.String(160), nullable=True)
    amount_paise = db.Column(db.Integer, nullable=False)
    currency = db.Column(db.String(10), nullable=False, default='INR')
    status = db.Column(db.String(30), nullable=False, default='Created')
    # Created, Paid, Failed, Refunded
    idempotency_key = db.Column(db.String(100), unique=True, nullable=False)
    failure_reason = db.Column(db.Text, nullable=True)
    verified_via = db.Column(db.String(30), nullable=True)  # signature, webhook
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    paid_at = db.Column(db.DateTime, nullable=True)

    plan = db.relationship('SubscriptionPlan', lazy=True)
    invoice = db.relationship('Invoice', backref='transaction', uselist=False, cascade="all, delete-orphan")


class Invoice(db.Model):
    """Generated billing receipt for a verified hospital subscription payment."""
    __tablename__ = 'invoices'
    id = db.Column(db.Integer, primary_key=True)
    invoice_number = db.Column(db.String(50), unique=True, nullable=False)
    transaction_id = db.Column(db.Integer, db.ForeignKey('payment_transactions.id', ondelete='CASCADE'), nullable=False, unique=True)
    hospital_id = db.Column(db.Integer, db.ForeignKey('hospitals.id', ondelete='CASCADE'), nullable=False)
    plan_name = db.Column(db.String(80), nullable=False)
    amount_inr = db.Column(db.Float, nullable=False)
    tax_inr = db.Column(db.Float, nullable=False, default=0.0)
    total_inr = db.Column(db.Float, nullable=False)
    billing_period_start = db.Column(db.DateTime, nullable=False)
    billing_period_end = db.Column(db.DateTime, nullable=False)
    issued_at = db.Column(db.DateTime, default=datetime.utcnow)


class WebhookEvent(db.Model):
    """Idempotency ledger for incoming Razorpay payment webhooks."""
    __tablename__ = 'webhook_events'
    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(db.String(100), unique=True, nullable=False)
    event_type = db.Column(db.String(80), nullable=False)
    signature_valid = db.Column(db.Boolean, default=False)
    payload_json = db.Column(db.Text, nullable=False)
    processed_at = db.Column(db.DateTime, default=datetime.utcnow)


class VerificationDocument(db.Model):
    """Institutional registration/license proof submitted during hospital verification."""
    __tablename__ = 'verification_documents'
    id = db.Column(db.Integer, primary_key=True)
    hospital_id = db.Column(db.Integer, db.ForeignKey('hospitals.id', ondelete='CASCADE'), nullable=False)
    doc_type = db.Column(db.String(60), nullable=False)
    file_path = db.Column(db.String(255), nullable=False)
    uploaded_by_staff_id = db.Column(db.Integer, db.ForeignKey('hospital_staff.id', ondelete='SET NULL'), nullable=True)
    review_status = db.Column(db.String(30), nullable=False, default='Pending')
    reviewer_notes = db.Column(db.Text, nullable=True)
    uploaded_at = db.Column(db.DateTime, default=datetime.utcnow)


class HospitalIssueReport(db.Model):
    """User-submitted report flagging incorrect or outdated hospital details/stock."""
    __tablename__ = 'hospital_issue_reports'
    id = db.Column(db.Integer, primary_key=True)
    hospital_id = db.Column(db.Integer, db.ForeignKey('hospitals.id', ondelete='CASCADE'), nullable=False)
    reporter_role = db.Column(db.String(30), nullable=False, default='anonymous')
    reporter_id = db.Column(db.Integer, nullable=True)
    issue_type = db.Column(db.String(80), nullable=False)
    description = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(30), nullable=False, default='Open')  # Open, Under Review, Resolved
    admin_notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    resolved_at = db.Column(db.DateTime, nullable=True)


class Notification(db.Model):
    __tablename__ = 'notifications'
    id = db.Column(db.Integer, primary_key=True)
    parent_id = db.Column(db.Integer, db.ForeignKey('parents.id', ondelete='CASCADE'), nullable=True)
    doctor_id = db.Column(db.Integer, db.ForeignKey('doctors.id', ondelete='CASCADE'), nullable=True)
    hospital_id = db.Column(db.Integer, db.ForeignKey('hospitals.id', ondelete='CASCADE'), nullable=True)
    title = db.Column(db.String(150), nullable=False)
    message = db.Column(db.Text, nullable=False)
    notification_type = db.Column(db.String(50), default='General')
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class QRCodeCard(db.Model):
    __tablename__ = 'qr_cards'
    id = db.Column(db.Integer, primary_key=True)
    child_id = db.Column(db.Integer, db.ForeignKey('children.id', ondelete='CASCADE'), nullable=False, unique=True)
    qr_code_path = db.Column(db.String(255), nullable=False)
    card_hash = db.Column(db.String(100), nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class MotherDietPlan(db.Model):
    __tablename__ = 'mother_diet_plans'
    id = db.Column(db.Integer, primary_key=True)
    parent_id = db.Column(db.Integer, db.ForeignKey('parents.id', ondelete='CASCADE'), nullable=False)
    child_id = db.Column(db.Integer, db.ForeignKey('children.id', ondelete='CASCADE'), nullable=False)
    doctor_id = db.Column(db.Integer, db.ForeignKey('doctors.id', ondelete='SET NULL'), nullable=True)
    recommendation_date = db.Column(db.Date, nullable=False, default=datetime.utcnow)
    general_recommendations = db.Column(db.Text, nullable=True)
    breakfast = db.Column(db.Text, nullable=True)
    mid_morning = db.Column(db.Text, nullable=True)
    lunch = db.Column(db.Text, nullable=True)
    evening_snack = db.Column(db.Text, nullable=True)
    dinner = db.Column(db.Text, nullable=True)
    foods_to_include = db.Column(db.Text, nullable=True)
    foods_to_avoid = db.Column(db.Text, nullable=True)
    hydration = db.Column(db.Text, nullable=True)
    additional_notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    doctor = db.relationship('Doctor', backref=db.backref('diet_plans', lazy=True))


class MedicalRecommendation(db.Model):
    __tablename__ = 'medical_recommendations'
    id = db.Column(db.Integer, primary_key=True)
    parent_id = db.Column(db.Integer, db.ForeignKey('parents.id', ondelete='CASCADE'), nullable=False)
    child_id = db.Column(db.Integer, db.ForeignKey('children.id', ondelete='CASCADE'), nullable=False)
    doctor_id = db.Column(db.Integer, db.ForeignKey('doctors.id', ondelete='SET NULL'), nullable=True)
    recommendation_date = db.Column(db.Date, nullable=False, default=datetime.utcnow)
    title = db.Column(db.String(200), nullable=False)
    medicine_name = db.Column(db.String(200), nullable=True)
    purpose = db.Column(db.Text, nullable=False)
    dosage_instructions = db.Column(db.Text, nullable=False)
    frequency = db.Column(db.String(100), nullable=False)
    duration = db.Column(db.String(100), nullable=False)
    start_date = db.Column(db.Date, nullable=True)
    end_date = db.Column(db.Date, nullable=True)
    additional_instructions = db.Column(db.Text, nullable=True)
    doctor_notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    doctor = db.relationship('Doctor', backref=db.backref('medical_recommendations', lazy=True))


class SmsDelivery(db.Model):
    """Audit record for simulated or gateway SMS delivery attempts."""
    __tablename__ = 'sms_deliveries'
    id = db.Column(db.Integer, primary_key=True)
    parent_id = db.Column(db.Integer, db.ForeignKey('parents.id', ondelete='SET NULL'), nullable=True)
    phone_number = db.Column(db.String(24), nullable=False)
    notification_type = db.Column(db.String(60), nullable=False, default='System')
    message = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(30), nullable=False, default='Queued')
    gateway_response = db.Column(db.Text, nullable=True)
    error_message = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    sent_at = db.Column(db.DateTime, nullable=True)


class RescheduleSlotSeat(db.Model):
    """One of ten atomic reservation seats for a hospital/date/time slot."""
    __tablename__ = 'reschedule_slot_seats'
    __table_args__ = (
        db.UniqueConstraint('hospital_id', 'preferred_date', 'preferred_time', 'seat_number',
                            name='uq_reschedule_slot_seat'),
        db.UniqueConstraint('request_id', name='uq_reschedule_slot_request'),
    )
    id = db.Column(db.Integer, primary_key=True)
    request_id = db.Column(db.Integer, db.ForeignKey('reschedule_requests.id', ondelete='CASCADE'), nullable=False)
    hospital_id = db.Column(db.Integer, db.ForeignKey('hospitals.id', ondelete='CASCADE'), nullable=False)
    preferred_date = db.Column(db.Date, nullable=False)
    preferred_time = db.Column(db.String(50), nullable=False)
    seat_number = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class AuditLog(db.Model):
    """Immutable audit trail for sensitive healthcare, inventory, payment & admin actions."""
    __tablename__ = 'audit_logs'
    id = db.Column(db.Integer, primary_key=True)
    actor_role = db.Column(db.String(30), nullable=False, default='system')
    actor_id = db.Column(db.Integer, nullable=True)
    actor_email = db.Column(db.String(120), nullable=True)
    action = db.Column(db.String(80), nullable=False)
    target_type = db.Column(db.String(60), nullable=True)
    target_id = db.Column(db.Integer, nullable=True)
    details = db.Column(db.Text, nullable=True)
    ip_address = db.Column(db.String(64), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class PilotInquiry(db.Model):
    """Institutional onboarding inquiry submitted by prospective hospitals/clinics."""
    __tablename__ = 'pilot_inquiries'
    id = db.Column(db.Integer, primary_key=True)
    organization_name = db.Column(db.String(160), nullable=False)
    organization_type = db.Column(db.String(60), nullable=False, default='Hospital')
    contact_name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(20), nullable=False)
    city = db.Column(db.String(100), nullable=False)
    selected_plan = db.Column(db.String(40), nullable=False, default='Standard')
    notes = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(30), nullable=False, default='New')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
