import csv
import io
import json
from datetime import datetime, timedelta
from flask import Blueprint, render_template, request, redirect, url_for, flash, Response, current_app
from flask_login import login_required, current_user
from models import (
    db, Admin, Parent, Doctor, Hospital, HospitalStaff, Vaccine, Child,
    VaccinationRecord, RescheduleRequest, HospitalInventory, InventoryBatch,
    StockMovement, Appointment, GrowthRecord, Notification, QRCodeCard,
    SmsDelivery, AuditLog, PilotInquiry, SubscriptionPlan,
    HospitalSubscription, PaymentTransaction, Invoice, VerificationDocument,
    HospitalIssueReport
)
from services.sms_service import normalize_phone_number
from services.payment_service import sync_expired_subscriptions
from utils import record_audit_log

admin_bp = Blueprint('admin', __name__, url_prefix='/admin')


@admin_bp.before_request
@login_required
def check_admin_role():
    if not isinstance(current_user, Admin):
        flash("Unauthorized Admin Access!", "danger")
        return redirect(url_for('auth.admin_login'))


@admin_bp.route('/dashboard')
def dashboard():
    sync_expired_subscriptions()
    total_parents = Parent.query.count()
    total_children = Child.query.count()
    total_doctors = Doctor.query.count()
    active_doctors = Doctor.query.filter_by(is_active=True).count()
    total_hospitals = Hospital.query.count()
    verified_hospitals = Hospital.query.filter_by(verification_status='Verified').count()
    pending_hospitals = Hospital.query.filter_by(verification_status='Pending Verification').count()

    vaccines_completed = VaccinationRecord.query.filter_by(status='Completed').count()
    vaccines_pending = VaccinationRecord.query.filter(VaccinationRecord.status.in_(['Upcoming', 'Pending Approval'])).count()
    vaccines_missed = VaccinationRecord.query.filter_by(status='Missed').count()
    total_records = vaccines_completed + vaccines_pending + vaccines_missed
    completion_rate = round((vaccines_completed / total_records) * 100, 1) if total_records > 0 else 0.0

    stale_cutoff = datetime.utcnow() - timedelta(days=int(current_app.config.get('STOCK_STALE_DAYS', 7)))
    stale_batches_count = InventoryBatch.query.filter(InventoryBatch.last_updated < stale_cutoff).count()
    low_stock_batches = InventoryBatch.query.filter(InventoryBatch.available_quantity < 10, InventoryBatch.is_active.is_(True)).all()
    open_issues_count = HospitalIssueReport.query.filter_by(status='Open').count()
    pending_inquiries = PilotInquiry.query.filter_by(status='New').count()
    paid_txns_count = PaymentTransaction.query.filter_by(status='Paid').count()
    recent_audits = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(6).all()

    district_counts = {}
    for p in Parent.query.all():
        key = p.district or 'Unspecified'
        district_counts[key] = district_counts.get(key, 0) + 1

    plan_counts = {'Basic': 0, 'Standard': 0, 'Premium': 0}
    for sub in HospitalSubscription.query.filter(HospitalSubscription.status == 'Active').all():
        if sub.is_currently_active and sub.plan:
            plan_counts[sub.plan.name] = plan_counts.get(sub.plan.name, 0) + 1

    return render_template(
        'admin/dashboard.html',
        total_parents=total_parents,
        total_children=total_children,
        total_doctors=total_doctors,
        active_doctors=active_doctors,
        total_hospitals=total_hospitals,
        verified_hospitals=verified_hospitals,
        pending_hospitals=pending_hospitals,
        vaccines_completed=vaccines_completed,
        vaccines_pending=vaccines_pending,
        vaccines_missed=vaccines_missed,
        completion_rate=completion_rate,
        stale_batches_count=stale_batches_count,
        low_stock_items=low_stock_batches,
        open_issues_count=open_issues_count,
        paid_txns_count=paid_txns_count,
        district_counts=district_counts,
        plan_counts=plan_counts,
        pending_inquiries=pending_inquiries,
        recent_audits=recent_audits
    )


@admin_bp.route('/parents')
def parents():
    query = request.args.get('search', '').strip()
    if query:
        parents_list = Parent.query.filter(
            (Parent.name.ilike(f'%{query}%')) |
            (Parent.email.ilike(f'%{query}%')) |
            (Parent.village.ilike(f'%{query}%')) |
            (Parent.district.ilike(f'%{query}%'))
        ).all()
    else:
        parents_list = Parent.query.order_by(Parent.created_at.desc()).all()

    return render_template('admin/parents.html', parents=parents_list, query=query)


@admin_bp.route('/parent/delete/<int:id>', methods=['POST'])
def delete_parent(id):
    parent = Parent.query.get_or_404(id)
    parent_name = parent.name
    parent_email = parent.email
    db.session.delete(parent)
    record_audit_log('parent_deleted', 'parent', id, f'Deleted parent {parent_name} ({parent_email})')
    db.session.commit()
    flash(f"Parent {parent_name} and associated child records deleted.", "info")
    return redirect(url_for('admin.parents'))


@admin_bp.route('/doctors')
def doctors():
    doctors_list = Doctor.query.order_by(Doctor.created_at.desc()).all()
    return render_template('admin/doctors.html', doctors=doctors_list)


@admin_bp.route('/doctor/create', methods=['GET', 'POST'])
def create_doctor():
    hospitals = Hospital.query.order_by(Hospital.name.asc()).all()

    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower()
        raw_phone = request.form.get('phone', '').strip()
        phone, phone_err = normalize_phone_number(raw_phone)
        registration_id = request.form.get('registration_id', '').strip()
        hospital_id = request.form.get('hospital_id', type=int)
        hospital_name = request.form.get('hospital_name', '').strip()
        hospital_location = request.form.get('hospital_location', '').strip()
        specialization = request.form.get('specialization', 'Pediatrician / Medical Officer').strip() or 'Pediatrician / Medical Officer'
        password = request.form.get('password', '')

        hospital = db.session.get(Hospital, hospital_id) if hospital_id else None
        if hospital:
            hospital_name = hospital_name or hospital.name
            hospital_location = hospital_location or f"{hospital.location}, {hospital.city or hospital.village}"

        if not all([name, email, registration_id, hospital_name, hospital_location, password]):
            flash("Please complete all required doctor details.", "danger")
            return render_template('admin/create_doctor.html', hospitals=hospitals, form_data=request.form)

        if phone_err:
            flash(phone_err, "danger")
            return render_template('admin/create_doctor.html', hospitals=hospitals, form_data=request.form)

        if len(password) < 8:
            flash("Doctor password must be at least 8 characters long.", "danger")
            return render_template('admin/create_doctor.html', hospitals=hospitals, form_data=request.form)

        if Doctor.query.filter(db.func.lower(Doctor.email) == email).first():
            flash("Doctor with this email already exists!", "warning")
            return render_template('admin/create_doctor.html', hospitals=hospitals, form_data=request.form)

        if Doctor.query.filter_by(registration_id=registration_id).first():
            flash("A doctor with this Medical Registration ID already exists!", "warning")
            return render_template('admin/create_doctor.html', hospitals=hospitals, form_data=request.form)

        doctor = Doctor(
            name=name,
            email=email,
            phone=phone,
            registration_id=registration_id,
            hospital_name=hospital_name,
            hospital_id=hospital.id if hospital else hospital_id,
            hospital_location=hospital_location,
            specialization=specialization,
            hospital_approval_status='Approved',
            is_active=True
        )
        doctor.set_password(password)

        db.session.add(doctor)
        db.session.flush()
        record_audit_log('doctor_created', 'doctor', doctor.id, f'Provisioned Dr. {name} ({registration_id}) at {hospital_name}')
        db.session.commit()

        flash(f"Doctor account for Dr. {name} created successfully!", "success")
        return redirect(url_for('admin.doctors'))

    return render_template('admin/create_doctor.html', hospitals=hospitals)


@admin_bp.route('/doctor/toggle-status/<int:id>', methods=['POST'])
def toggle_doctor_status(id):
    doctor = Doctor.query.get_or_404(id)
    doctor.is_active = not doctor.is_active
    doctor.hospital_approval_status = 'Approved' if doctor.is_active else 'Rejected'
    status_str = "Activated" if doctor.is_active else "Deactivated"
    record_audit_log('doctor_status_toggled', 'doctor', doctor.id, f'Dr. {doctor.name} {status_str}')
    db.session.commit()
    flash(f"Doctor Dr. {doctor.name} has been {status_str}.", "info")
    return redirect(url_for('admin.doctors'))


@admin_bp.route('/hospitals', methods=['GET', 'POST'])
def hospitals():
    sync_expired_subscriptions()
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        hospital_type = request.form.get('hospital_type', 'Government')
        location = request.form.get('location', '').strip()
        city = request.form.get('village', '').strip()
        district = request.form.get('district', '').strip()
        pincode = request.form.get('pincode', '').strip()
        raw_phone = request.form.get('contact_number', '').strip()
        contact_number, phone_err = normalize_phone_number(raw_phone)
        official_email = request.form.get('official_email', '').strip().lower() or None
        timings = request.form.get('timings', '9:00 AM - 5:00 PM').strip() or '9:00 AM - 5:00 PM'
        license_number = request.form.get('license_number', '').strip() or None

        if not all([name, location, city, district, pincode]) or phone_err:
            flash(phone_err or "Please fill in all required hospital details with a valid contact number.", "danger")
            return redirect(url_for('admin.hospitals'))

        hospital = Hospital(
            name=name,
            hospital_type=hospital_type,
            location=location,
            village=city,
            city=city,
            district=district,
            pincode=pincode,
            contact_number=contact_number,
            official_email=official_email,
            timings=timings,
            license_number=license_number,
            verification_status='Pending Verification',
            subscription_plan='None',
            subscription_status='Inactive'
        )
        db.session.add(hospital)
        db.session.flush()
        record_audit_log('hospital_created_admin', 'hospital', hospital.id, f'Added {name} ({hospital_type}) pending verification')
        db.session.commit()
        flash(f"Hospital {name} added as Pending Verification. Verify institutional details to publish it.", "success")
        return redirect(url_for('admin.hospitals'))

    hospitals_list = Hospital.query.order_by(Hospital.id.asc()).all()
    inquiries = PilotInquiry.query.order_by(PilotInquiry.created_at.desc()).all()
    issue_reports = HospitalIssueReport.query.order_by(HospitalIssueReport.created_at.desc()).all()
    return render_template('admin/hospitals.html', hospitals=hospitals_list, inquiries=inquiries, issue_reports=issue_reports)


@admin_bp.route('/hospital/verify/<int:id>', methods=['POST'])
def verify_hospital(id):
    hospital = Hospital.query.get_or_404(id)
    new_status = request.form.get('verification_status', '').strip()
    notes = request.form.get('verification_notes', '').strip()
    allowed = ('Verified', 'Pending Verification', 'Verification Expired', 'Rejected')
    if new_status not in allowed:
        flash('Invalid verification status.', 'danger')
        return redirect(url_for('admin.hospitals'))

    hospital.verification_status = new_status
    hospital.verification_notes = notes or None
    if new_status == 'Verified':
        hospital.last_verified_at = datetime.utcnow()
        hospital.verified_by_admin_id = current_user.id
        for doc in hospital.documents:
            if doc.review_status == 'Pending':
                doc.review_status = 'Verified'
    elif new_status == 'Rejected':
        for doc in hospital.documents:
            if doc.review_status == 'Pending':
                doc.review_status = 'Rejected'

    db.session.add(Notification(
        hospital_id=hospital.id,
        title=f'Hospital Verification: {new_status}',
        message=f'Admin updated verification status for {hospital.name} to {new_status}. {notes}',
        notification_type='Verification'
    ))
    record_audit_log('hospital_verification_updated', 'hospital', hospital.id, f'{hospital.name} -> {new_status} ({notes})')
    db.session.commit()
    flash(f'Verification status for {hospital.name} updated to {new_status}.', 'success')
    return redirect(url_for('admin.hospitals'))


@admin_bp.route('/hospital/delete/<int:id>', methods=['POST'])
def delete_hospital(id):
    hospital = Hospital.query.get_or_404(id)
    h_name = hospital.name
    db.session.delete(hospital)
    record_audit_log('hospital_deleted', 'hospital', id, f'Deleted hospital {h_name}')
    db.session.commit()
    flash(f"Hospital {h_name} deleted.", "info")
    return redirect(url_for('admin.hospitals'))


@admin_bp.route('/subscriptions')
def subscriptions():
    """Read-only monitoring of hospital Razorpay subscriptions, transactions, and invoices."""
    sync_expired_subscriptions()
    subs = HospitalSubscription.query.order_by(HospitalSubscription.created_at.desc()).all()
    txns = PaymentTransaction.query.order_by(PaymentTransaction.created_at.desc()).limit(50).all()
    return render_template('admin/subscriptions.html', subscriptions=subs, transactions=txns)


@admin_bp.route('/issue-report/<int:id>/resolve', methods=['POST'])
def resolve_issue_report(id):
    report = HospitalIssueReport.query.get_or_404(id)
    new_status = request.form.get('status', 'Resolved')
    notes = request.form.get('admin_notes', '').strip()
    if new_status not in ('Open', 'Under Review', 'Resolved'):
        new_status = 'Resolved'
    report.status = new_status
    report.admin_notes = notes or report.admin_notes
    if new_status == 'Resolved':
        report.resolved_at = datetime.utcnow()
    record_audit_log('hospital_issue_updated', 'hospital_issue_report', report.id, f'Status -> {new_status}: {notes}')
    db.session.commit()
    flash(f'Issue report #{report.id} updated to {new_status}.', 'success')
    return redirect(url_for('admin.hospitals'))


@admin_bp.route('/pilot-inquiry/<int:id>/status', methods=['POST'])
def update_inquiry_status(id):
    inquiry = PilotInquiry.query.get_or_404(id)
    new_status = request.form.get('status', 'Reviewed')
    if new_status not in ('New', 'Reviewed', 'Scheduled'):
        new_status = 'Reviewed'
    inquiry.status = new_status
    record_audit_log('pilot_inquiry_updated', 'pilot_inquiry', inquiry.id, f'{inquiry.organization_name} -> {new_status}')
    db.session.commit()
    flash(f"Inquiry for {inquiry.organization_name} marked {new_status}.", "success")
    return redirect(url_for('admin.hospitals'))


@admin_bp.route('/vaccines', methods=['GET', 'POST'])
def vaccines():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        dose = request.form.get('dose', '').strip()
        disease_prevented = request.form.get('disease_prevented', '').strip()
        age_group = request.form.get('age_group', '').strip()
        description = request.form.get('description', '').strip()
        is_mandatory = bool(request.form.get('is_mandatory'))
        try:
            age_days = int(request.form.get('age_days', 0))
            govt_cost = float(request.form.get('govt_cost', 0.0))
            private_cost = float(request.form.get('private_cost', 0.0))
            if age_days < 0 or govt_cost < 0 or private_cost < 0:
                raise ValueError("Numeric values cannot be negative.")
        except (ValueError, TypeError):
            flash("Please provide valid non-negative numbers for Age Days and Costs.", "danger")
            return redirect(url_for('admin.vaccines'))

        if not all([name, dose, disease_prevented, age_group]):
            flash("All vaccine fields are required.", "danger")
            return redirect(url_for('admin.vaccines'))

        vaccine = Vaccine(
            name=name,
            dose=dose,
            disease_prevented=disease_prevented,
            age_group=age_group,
            age_days=age_days,
            is_mandatory=is_mandatory,
            govt_cost=govt_cost,
            private_cost=private_cost,
            description=description
        )
        db.session.add(vaccine)
        db.session.flush()
        record_audit_log('vaccine_created', 'vaccine', vaccine.id, f'Added UIP vaccine {name} ({age_group})')
        db.session.commit()
        flash(f"Vaccine {name} added to universal immunization schedule!", "success")
        return redirect(url_for('admin.vaccines'))

    vaccines_list = Vaccine.query.order_by(Vaccine.age_days.asc()).all()
    return render_template('admin/vaccines.html', vaccines=vaccines_list)


@admin_bp.route('/vaccine/delete/<int:id>', methods=['POST'])
def delete_vaccine(id):
    vaccine = Vaccine.query.get_or_404(id)
    v_name = vaccine.name
    db.session.delete(vaccine)
    record_audit_log('vaccine_deleted', 'vaccine', id, f'Deleted vaccine {v_name}')
    db.session.commit()
    flash(f"Vaccine {v_name} deleted.", "info")
    return redirect(url_for('admin.vaccines'))


@admin_bp.route('/inventory', methods=['GET', 'POST'])
def inventory():
    """Admin monitoring of real batch-level vaccine inventory & staleness across all hospitals."""
    if request.method == 'POST':
        batch_id = request.form.get('batch_id', type=int)
        new_status = request.form.get('verification_status', 'Verified')
        batch = InventoryBatch.query.get_or_404(batch_id)
        if new_status in ('Verified', 'Unverified', 'Expired'):
            batch.verification_status = new_status
            record_audit_log('admin_batch_verification_updated', 'inventory_batch', batch.id, f'Batch {batch.batch_number} -> {new_status}')
            db.session.commit()
            flash(f'Batch {batch.batch_number} status set to {new_status}.', 'success')
        return redirect(url_for('admin.inventory'))

    batches = InventoryBatch.query.order_by(InventoryBatch.last_updated.desc()).all()
    stale_days = int(current_app.config.get('STOCK_STALE_DAYS', 7))
    return render_template('admin/inventory.html', batches=batches, stale_days=stale_days)


@admin_bp.route('/reports')
def reports():
    total_children = Child.query.count()
    completed_records = VaccinationRecord.query.filter_by(status='Completed').count()
    missed_records = VaccinationRecord.query.filter_by(status='Missed').count()
    upcoming_records = VaccinationRecord.query.filter_by(status='Upcoming').count()
    pending_approval_records = VaccinationRecord.query.filter_by(status='Pending Approval').count()
    sms_logs = SmsDelivery.query.order_by(SmsDelivery.created_at.desc()).limit(25).all()
    reschedule_approved = RescheduleRequest.query.filter_by(status='Approved').count()
    reschedule_pending = RescheduleRequest.query.filter_by(status='Pending').count()

    return render_template(
        'admin/reports.html',
        total_children=total_children,
        completed_records=completed_records,
        missed_records=missed_records,
        upcoming_records=upcoming_records,
        pending_approval_records=pending_approval_records,
        reschedule_approved=reschedule_approved,
        reschedule_pending=reschedule_pending,
        sms_logs=sms_logs
    )


@admin_bp.route('/reports/export-csv')
def export_csv():
    records = VaccinationRecord.query.all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Record ID', 'Child ID', 'Child Name', 'Parent Name', 'District', 'Vaccine', 'Due Date', 'Status', 'Given Date', 'Doctor', 'Batch'])

    for r in records:
        writer.writerow([
            r.id,
            f"KB-{r.child_id:05d}",
            r.child.name if r.child else 'N/A',
            r.child.parent.name if r.child and r.child.parent else 'N/A',
            r.child.parent.district if r.child and r.child.parent else 'N/A',
            r.vaccine.name if r.vaccine else 'N/A',
            r.due_date.strftime('%Y-%m-%d') if r.due_date else '',
            r.status,
            r.given_date.strftime('%Y-%m-%d') if r.given_date else '',
            r.doctor.name if r.doctor else 'N/A',
            r.batch_number or ''
        ])

    record_audit_log('vaccination_csv_exported', 'system', None, f'Exported {len(records)} vaccination records', commit=True)
    output.seek(0)
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment;filename=kidbloom_vaccination_report.csv"}
    )


@admin_bp.route('/backup/download')
def download_backup():
    """Export a sanitized JSON backup of healthcare & platform records (excluding password hashes)."""
    def serialize_val(v):
        if isinstance(v, datetime):
            return v.isoformat()
        if hasattr(v, 'isoformat'):
            return v.isoformat()
        return v

    def dump_table(model_cls, exclude_cols=None):
        exclude = set(exclude_cols or ())
        rows_out = []
        for row in model_cls.query.all():
            item = {}
            for col in model_cls.__table__.columns:
                if col.name in exclude:
                    continue
                item[col.name] = serialize_val(getattr(row, col.name))
            rows_out.append(item)
        return rows_out

    payload = {
        'exported_at': datetime.utcnow().isoformat() + 'Z',
        'platform': 'KidBloom Healthcare Platform',
        'tables': {
            'hospitals': dump_table(Hospital),
            'hospital_staff': dump_table(HospitalStaff, exclude_cols={'password_hash'}),
            'vaccines': dump_table(Vaccine),
            'parents': dump_table(Parent, exclude_cols={'password_hash'}),
            'doctors': dump_table(Doctor, exclude_cols={'password_hash'}),
            'children': dump_table(Child),
            'vaccination_records': dump_table(VaccinationRecord),
            'appointments': dump_table(Appointment),
            'inventory_batches': dump_table(InventoryBatch),
            'stock_movements': dump_table(StockMovement),
            'hospital_subscriptions': dump_table(HospitalSubscription),
            'payment_transactions': dump_table(PaymentTransaction, exclude_cols={'razorpay_signature'}),
            'invoices': dump_table(Invoice),
            'growth_records': dump_table(GrowthRecord),
            'reschedule_requests': dump_table(RescheduleRequest),
            'pilot_inquiries': dump_table(PilotInquiry),
            'audit_logs': dump_table(AuditLog)
        }
    }
    record_audit_log('database_backup_exported', 'system', None, 'Sanitized JSON database backup downloaded', commit=True)
    stamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
    return Response(
        json.dumps(payload, indent=2),
        mimetype='application/json',
        headers={'Content-Disposition': f'attachment;filename=kidbloom_backup_{stamp}.json'}
    )


@admin_bp.route('/audit-logs')
def audit_logs():
    role_filter = request.args.get('role', 'all').strip()
    query = AuditLog.query
    if role_filter in ('parent', 'doctor', 'hospital', 'admin', 'system', 'anonymous'):
        query = query.filter_by(actor_role=role_filter)
    logs = query.order_by(AuditLog.created_at.desc()).limit(150).all()
    return render_template('admin/audit_logs.html', logs=logs, role_filter=role_filter)


MODEL_MAP = {
    'admin': Admin,
    'parents': Parent,
    'children': Child,
    'doctors': Doctor,
    'hospitals': Hospital,
    'hospital_staff': HospitalStaff,
    'vaccines': Vaccine,
    'vaccination_records': VaccinationRecord,
    'appointments': Appointment,
    'inventory_batches': InventoryBatch,
    'stock_movements': StockMovement,
    'hospital_subscriptions': HospitalSubscription,
    'payment_transactions': PaymentTransaction,
    'invoices': Invoice,
    'reschedule_requests': RescheduleRequest,
    'growth_records': GrowthRecord,
    'notifications': Notification,
    'qr_cards': QRCodeCard,
    'sms_deliveries': SmsDelivery,
    'pilot_inquiries': PilotInquiry,
    'hospital_issue_reports': HospitalIssueReport,
    'audit_logs': AuditLog
}


@admin_bp.route('/live-database')
def live_database():
    table_name = request.args.get('table', 'parents')
    if table_name not in MODEL_MAP:
        table_name = 'parents'

    model_cls = MODEL_MAP[table_name]
    columns = [column.name for column in model_cls.__table__.columns]
    rows = model_cls.query.all()
    tables = list(MODEL_MAP.keys())

    return render_template(
        'admin/live_database.html',
        tables=tables,
        current_table=table_name,
        columns=columns,
        rows=rows
    )


@admin_bp.route('/live-database/delete-row', methods=['POST'])
def delete_db_row():
    table_name = request.form.get('table_name')
    row_id = request.form.get('row_id', type=int)

    if table_name in ('audit_logs', 'stock_movements', 'payment_transactions', 'invoices'):
        flash(f"Table '{table_name}' is an immutable financial/audit ledger and rows cannot be deleted.", "danger")
        return redirect(url_for('admin.live_database', table=table_name))

    if table_name == 'admin' and row_id == current_user.id:
        flash("You cannot delete your own active administrator account.", "danger")
        return redirect(url_for('admin.live_database', table=table_name))

    if table_name in MODEL_MAP:
        model_cls = MODEL_MAP[table_name]
        row = db.session.get(model_cls, row_id)
        if row:
            db.session.delete(row)
            record_audit_log('admin_live_db_row_deleted', table_name, row_id, f'Deleted row #{row_id} from {table_name}')
            db.session.commit()
            flash(f"Row #{row_id} deleted from table '{table_name}'.", "info")

    return redirect(url_for('admin.live_database', table=table_name))
