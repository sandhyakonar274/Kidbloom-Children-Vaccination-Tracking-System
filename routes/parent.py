import os
from datetime import datetime, timedelta, date
import calendar
from flask import Blueprint, render_template, request, redirect, url_for, flash, current_app, jsonify, send_from_directory
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename
from models import (
    db, Parent, Child, Vaccine, VaccinationRecord, RescheduleRequest,
    GrowthRecord, Hospital, HospitalInventory, InventoryBatch, Appointment,
    HospitalIssueReport, Notification, QRCodeCard,
    MotherDietPlan, MedicalRecommendation, RescheduleSlotSeat
)
from sqlalchemy.exc import IntegrityError
from utils import (
    generate_vaccination_schedule, generate_qr_card, generate_pdf_vaccination_report,
    allowed_image_file, sync_child_overdue_records, compute_child_immunization_score,
    record_audit_log
)
from services.inventory_service import get_vaccine_availability_summary, release_dose_for_appointment

parent_bp = Blueprint('parent', __name__, url_prefix='/parent')


@parent_bp.before_request
def check_parent_role():
    # Allow read-only public verified hospital directory & vaccine cost comparison for visitors & parents.
    if request.endpoint in ('parent.hospital_search', 'parent.cost_comparison', 'parent.report_hospital_issue'):
        return None
    if not current_user.is_authenticated:
        return current_app.login_manager.unauthorized()
    if not isinstance(current_user, Parent):
        flash("Access denied. Parent access required.", "danger")
        return redirect(url_for('auth.login'))


@parent_bp.route('/mother-portal')
def mother_portal():
    """Pregnancy and postpartum wellness portal for the authenticated parent/mother."""
    children = Child.query.filter_by(parent_id=current_user.id).order_by(Child.dob.desc()).all()
    selected_child_id = request.args.get('child_id', type=int)
    selected_child = next((c for c in children if c.id == selected_child_id), children[0] if children else None)
    growth_history = GrowthRecord.query.filter_by(child_id=selected_child.id).order_by(GrowthRecord.record_date.asc()).all() if selected_child else []
    return render_template('parent/mother_portal.html', children=children, selected_child=selected_child,
                           growth_history=growth_history, today=date.today().isoformat())


@parent_bp.route('/dashboard')
def dashboard():
    children = Child.query.filter_by(parent_id=current_user.id).all()
    selected_child_id = request.args.get('child_id', type=int)

    selected_child = None
    if selected_child_id:
        selected_child = Child.query.filter_by(id=selected_child_id, parent_id=current_user.id).first()

    if not selected_child and children:
        selected_child = children[0]

    total_completed = 0
    total_upcoming = 0
    total_missed = 0
    total_pending_approval = 0
    records = []
    next_vaccine = None
    health_score = 100
    health_score_label = "No Child Selected"
    child_appointments = []

    if selected_child:
        sync_child_overdue_records(selected_child.id)
        records = VaccinationRecord.query.filter_by(child_id=selected_child.id).order_by(VaccinationRecord.due_date.asc()).all()
        for r in records:
            if r.status == 'Completed':
                total_completed += 1
            elif r.status == 'Upcoming':
                total_upcoming += 1
                if not next_vaccine:
                    next_vaccine = r
            elif r.status == 'Missed':
                total_missed += 1
            elif r.status == 'Pending Approval':
                total_pending_approval += 1
        health_score, health_score_label = compute_child_immunization_score(records)
        child_appointments = Appointment.query.filter_by(child_id=selected_child.id).order_by(Appointment.created_at.desc()).limit(5).all()

    notifications = Notification.query.filter_by(parent_id=current_user.id).order_by(Notification.created_at.desc()).limit(5).all()
    unread_count = Notification.query.filter_by(parent_id=current_user.id, is_read=False).count()

    return render_template(
        'parent/dashboard.html',
        children=children,
        selected_child=selected_child,
        records=records,
        total_completed=total_completed,
        total_upcoming=total_upcoming,
        total_missed=total_missed,
        total_pending_approval=total_pending_approval,
        next_vaccine=next_vaccine,
        health_score=health_score,
        health_score_label=health_score_label,
        notifications=notifications,
        unread_count=unread_count,
        child_appointments=child_appointments
    )


@parent_bp.route('/children')
def children_list():
    children = Child.query.filter_by(parent_id=current_user.id).all()
    return render_template('parent/children_list.html', children=children)


@parent_bp.route('/add-child', methods=['GET', 'POST'])
def add_child():
    today = datetime.now().date()
    today_str = today.strftime('%Y-%m-%d')

    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        dob_str = request.form.get('dob', '')
        gender = request.form.get('gender', 'Male')
        blood_group = request.form.get('blood_group', 'O+')
        parent_relation = request.form.get('parent_relation', 'Mother')
        birth_hospital = request.form.get('birth_hospital', '').strip() or 'Not specified'

        if not name:
            flash("Child name is required.", "danger")
            return render_template('parent/add_child.html', today_date=today_str, form_data=request.form)

        try:
            birth_weight = float(request.form.get('birth_weight', '0'))
            birth_height = float(request.form.get('birth_height', '0'))
            if not (0.5 <= birth_weight <= 25.0) or not (20.0 <= birth_height <= 140.0):
                raise ValueError('Out of valid clinical range')
        except (ValueError, TypeError):
            flash("Please enter realistic birth weight (0.5–25 kg) and birth height (20–140 cm).", "danger")
            return render_template('parent/add_child.html', today_date=today_str, form_data=request.form)

        try:
            dob = datetime.strptime(dob_str, '%Y-%m-%d').date()
            if dob > today:
                flash("Date of Birth cannot be in the future.", "danger")
                return render_template('parent/add_child.html', today_date=today_str, form_data=request.form)
        except (ValueError, TypeError):
            flash("Please enter a valid Date of Birth.", "danger")
            return render_template('parent/add_child.html', today_date=today_str, form_data=request.form)

        photo_filename = 'default_child.png'
        if 'photo' in request.files:
            file = request.files['photo']
            if file and file.filename != '':
                if not allowed_image_file(file.filename):
                    flash("Invalid photo format. Please upload PNG, JPG, JPEG, or WEBP.", "danger")
                    return render_template('parent/add_child.html', today_date=today_str, form_data=request.form)
                safe_name = secure_filename(file.filename)
                ext = safe_name.rsplit('.', 1)[-1].lower()
                photo_filename = f"child_{current_user.id}_{datetime.now().strftime('%Y%m%d%H%M%S')}.{ext}"
                upload_path = os.path.join(current_app.config['UPLOAD_FOLDER'], photo_filename)
                file.save(upload_path)

        child = Child(
            parent_id=current_user.id,
            name=name,
            photo=photo_filename,
            dob=dob,
            gender=gender,
            blood_group=blood_group,
            birth_weight=birth_weight,
            birth_height=birth_height,
            parent_relation=parent_relation,
            birth_hospital=birth_hospital
        )
        db.session.add(child)
        db.session.commit()

        generate_vaccination_schedule(child)

        growth = GrowthRecord(
            child_id=child.id,
            record_date=dob,
            age_months=0,
            weight_kg=birth_weight,
            height_cm=birth_height,
            head_circ_cm=35.0,
            doctor_remarks="Birth physical measurement recorded at registration."
        )
        db.session.add(growth)
        generate_qr_card(child, current_app.config['QR_FOLDER'])

        record_audit_log(
            'child_created',
            'child',
            child.id,
            f'Created child profile {child.name} (DOB {child.dob.isoformat()})',
            commit=False
        )
        db.session.commit()

        flash(f"Child profile for {name} registered successfully! Schedule generated for age {child.age_display}.", "success")
        return redirect(url_for('parent.schedule', child_id=child.id))

    return render_template('parent/add_child.html', today_date=today_str)


@parent_bp.route('/schedule/<int:child_id>')
def schedule(child_id):
    child = Child.query.filter_by(id=child_id, parent_id=current_user.id).first_or_404()
    sync_child_overdue_records(child.id)
    records = VaccinationRecord.query.filter_by(child_id=child.id).order_by(VaccinationRecord.due_date.asc()).all()

    total_vaccines = len(records)
    completed_count = sum(1 for r in records if r.status == 'Completed')
    missed_count = sum(1 for r in records if r.status == 'Missed')
    upcoming_count = sum(1 for r in records if r.status == 'Upcoming')
    pending_count = sum(1 for r in records if r.status == 'Pending Approval')
    progress_percent = int((completed_count / total_vaccines) * 100) if total_vaccines > 0 else 0

    return render_template(
        'parent/vaccine_schedule.html',
        child=child,
        records=records,
        completed_count=completed_count,
        missed_count=missed_count,
        upcoming_count=upcoming_count,
        pending_count=pending_count,
        progress_percent=progress_percent
    )


@parent_bp.route('/appointments')
def appointments():
    appts = Appointment.query.filter_by(parent_id=current_user.id).order_by(Appointment.created_at.desc()).all()
    return render_template('parent/appointments.html', appointments=appts)


@parent_bp.route('/book-appointment', methods=['GET', 'POST'])
def book_appointment():
    children = Child.query.filter_by(parent_id=current_user.id).all()
    selected_child_id = request.args.get('child_id', type=int) or (children[0].id if children else None)
    selected_record_id = request.args.get('record_id', type=int)
    verified_hospitals = Hospital.query.filter_by(verification_status='Verified').order_by(Hospital.name.asc()).all()

    eligible_records = []
    if selected_child_id:
        sync_child_overdue_records(selected_child_id)
        eligible_records = VaccinationRecord.query.filter(
            VaccinationRecord.child_id == selected_child_id,
            VaccinationRecord.status.in_(['Upcoming', 'Missed'])
        ).order_by(VaccinationRecord.due_date.asc()).all()

    # Build real verified stock availability map per hospital & vaccine
    hospital_stock_cards = []
    for h in verified_hospitals:
        avail = get_vaccine_availability_summary(h.id)
        hospital_stock_cards.append({'hospital': h, 'availability': avail})

    if request.method == 'POST':
        child_id = request.form.get('child_id', type=int)
        record_id = request.form.get('record_id', type=int)
        hospital_id = request.form.get('hospital_id', type=int)
        appt_date_str = request.form.get('appointment_date', '').strip()
        time_slot = request.form.get('time_slot', 'Morning (9:00 AM - 12:00 PM)').strip()
        notes = request.form.get('notes', '').strip()

        child = Child.query.filter_by(id=child_id, parent_id=current_user.id).first()
        record = VaccinationRecord.query.filter_by(id=record_id, child_id=child_id).first() if child else None
        hospital = Hospital.query.filter_by(id=hospital_id, verification_status='Verified').first()

        if not child or not record or record.status not in ('Upcoming', 'Missed'):
            flash('Please select a valid child and an eligible due/missed vaccine.', 'danger')
            return redirect(url_for('parent.book_appointment'))
        if not hospital:
            flash('Selected hospital is not currently verified for appointment booking.', 'danger')
            return redirect(url_for('parent.book_appointment', child_id=child.id, record_id=record.id))

        try:
            appt_date = datetime.strptime(appt_date_str, '%Y-%m-%d').date()
            if appt_date < date.today():
                raise ValueError('Appointment date cannot be in the past.')
        except (ValueError, TypeError) as exc:
            flash(str(exc) if 'past' in str(exc) else 'Enter a valid appointment date.', 'danger')
            return redirect(url_for('parent.book_appointment', child_id=child.id, record_id=record.id))

        # Check verified non-stale stock before accepting booking request
        avail = get_vaccine_availability_summary(hospital.id, vaccine_id=record.vaccine_id).get(record.vaccine_id)
        if not avail or avail['verified_available'] < 1:
            flash(
                f"{hospital.name} does not currently have confirmed verified stock for {record.vaccine.name} "
                f"(Status: {avail['status_label'] if avail else 'Unavailable'}). Please choose another verified hospital.",
                'warning'
            )
            return redirect(url_for('parent.book_appointment', child_id=child.id, record_id=record.id))

        existing_active = Appointment.query.filter(
            Appointment.record_id == record.id,
            Appointment.status.in_(['Requested', 'Confirmed'])
        ).first()
        if existing_active:
            flash('An active appointment request already exists for this vaccine dose.', 'warning')
            return redirect(url_for('parent.appointments'))

        appt = Appointment(
            child_id=child.id,
            parent_id=current_user.id,
            record_id=record.id,
            hospital_id=hospital.id,
            vaccine_id=record.vaccine_id,
            appointment_date=appt_date,
            time_slot=time_slot,
            status='Requested',
            reserved_quantity=0,
            notes=notes
        )
        db.session.add(appt)
        db.session.flush()
        db.session.add(Notification(
            hospital_id=hospital.id,
            title='New Appointment Request',
            message=f'{current_user.name} requested {record.vaccine.name} for {child.name} on {appt_date:%d %b %Y} ({time_slot}).',
            notification_type='Appointment'
        ))
        record_audit_log(
            'appointment_requested',
            'appointment',
            appt.id,
            f'Parent requested {record.vaccine.name} at {hospital.name} for {appt_date.isoformat()}'
        )
        db.session.commit()
        flash(f'Appointment request submitted to {hospital.name}. Stock will be reserved once hospital staff confirms.', 'success')
        return redirect(url_for('parent.appointments'))

    return render_template(
        'parent/book_appointment.html',
        children=children,
        selected_child_id=selected_child_id,
        selected_record_id=selected_record_id,
        eligible_records=eligible_records,
        hospital_stock_cards=hospital_stock_cards,
        today=date.today().isoformat()
    )


@parent_bp.route('/appointment/<int:appointment_id>/cancel', methods=['POST'])
def cancel_appointment(appointment_id):
    appt = Appointment.query.filter_by(id=appointment_id, parent_id=current_user.id).first_or_404()
    if appt.status not in ('Requested', 'Confirmed'):
        flash('Only requested or confirmed appointments can be cancelled.', 'warning')
        return redirect(url_for('parent.appointments'))

    release_dose_for_appointment(appt, 'parent', current_user.id, current_user.name, reason='Cancelled by parent')
    appt.status = 'Cancelled'
    record_audit_log('appointment_cancelled', 'appointment', appt.id, 'Parent cancelled appointment and released reserved dose')
    db.session.commit()
    flash('Appointment cancelled and any reserved vaccine dose released.', 'info')
    return redirect(url_for('parent.appointments'))


RESCHEDULE_SLOT_CAPACITY = 10
ALLOWED_RESCHEDULE_SLOTS = {
    'Morning (9:00 AM - 12:00 PM)',
    'Afternoon (1:00 PM - 4:00 PM)',
    'Evening (4:00 PM - 6:00 PM)',
}


ACTIVE_RESCHEDULE_STATUSES = ('Pending', 'Approved')


def _active_seat_query(hospital_id, preferred_date, preferred_time, exclude_request_id=None):
    query = (
        RescheduleSlotSeat.query
        .join(RescheduleRequest, RescheduleSlotSeat.request_id == RescheduleRequest.id)
        .filter(
            RescheduleSlotSeat.hospital_id == hospital_id,
            RescheduleSlotSeat.preferred_date == preferred_date,
            RescheduleSlotSeat.preferred_time == preferred_time,
            RescheduleRequest.status.in_(ACTIVE_RESCHEDULE_STATUSES),
        )
    )
    if exclude_request_id is not None:
        query = query.filter(RescheduleSlotSeat.request_id != exclude_request_id)
    return query


def _cleanup_stale_slot_seats(hospital_id=None, preferred_date=None, preferred_time=None, request_id=None):
    """Delete orphaned or non-active RescheduleSlotSeat rows so stale records never block slots."""
    if request_id is not None:
        RescheduleSlotSeat.query.filter_by(request_id=request_id).delete(synchronize_session=False)
    active_ids = db.session.query(RescheduleRequest.id).filter(
        RescheduleRequest.status.in_(ACTIVE_RESCHEDULE_STATUSES)
    ).scalar_subquery()
    stale_query = RescheduleSlotSeat.query.filter(~RescheduleSlotSeat.request_id.in_(active_ids))
    if hospital_id is not None and preferred_date is not None and preferred_time is not None:
        stale_query = stale_query.filter(
            RescheduleSlotSeat.hospital_id == hospital_id,
            RescheduleSlotSeat.preferred_date == preferred_date,
            RescheduleSlotSeat.preferred_time == preferred_time,
        )
    stale_query.delete(synchronize_session=False)


def _slot_usage(hospital_id, preferred_date, preferred_time, exclude_request_id=None):
    seat_count = _active_seat_query(
        hospital_id, preferred_date, preferred_time, exclude_request_id=exclude_request_id
    ).count()

    seated_request_ids = db.session.query(RescheduleSlotSeat.request_id).scalar_subquery()
    legacy_query = RescheduleRequest.query.filter(
        RescheduleRequest.hospital_id == hospital_id,
        RescheduleRequest.preferred_date == preferred_date,
        RescheduleRequest.preferred_time == preferred_time,
        RescheduleRequest.status.in_(ACTIVE_RESCHEDULE_STATUSES),
        ~RescheduleRequest.id.in_(seated_request_ids)
    )
    if exclude_request_id is not None:
        legacy_query = legacy_query.filter(RescheduleRequest.id != exclude_request_id)
    legacy_count = legacy_query.count()
    return seat_count + legacy_count


def _reserve_slot_seat(reschedule_request):
    _cleanup_stale_slot_seats(
        hospital_id=reschedule_request.hospital_id,
        preferred_date=reschedule_request.preferred_date,
        preferred_time=reschedule_request.preferred_time,
        request_id=reschedule_request.id,
    )
    used = _slot_usage(reschedule_request.hospital_id, reschedule_request.preferred_date,
                       reschedule_request.preferred_time, exclude_request_id=reschedule_request.id)
    if used >= RESCHEDULE_SLOT_CAPACITY:
        return False
    active_seat_count = _active_seat_query(
        reschedule_request.hospital_id,
        reschedule_request.preferred_date,
        reschedule_request.preferred_time,
        exclude_request_id=reschedule_request.id,
    ).count()
    legacy_count = max(0, used - active_seat_count)
    max_seat = RESCHEDULE_SLOT_CAPACITY - legacy_count
    if max_seat <= 0:
        return False
    for seat_number in range(1, max_seat + 1):
        try:
            with db.session.begin_nested():
                seat = RescheduleSlotSeat(
                    request_id=reschedule_request.id,
                    hospital_id=reschedule_request.hospital_id,
                    preferred_date=reschedule_request.preferred_date,
                    preferred_time=reschedule_request.preferred_time,
                    seat_number=seat_number
                )
                db.session.add(seat)
                db.session.flush()
            return True
        except IntegrityError:
            continue
    return False


@parent_bp.route('/reschedule-availability')
def reschedule_availability():
    try:
        hospital_id = request.args.get('hospital_id', type=int)
        preferred_date = datetime.strptime(request.args.get('date', ''), '%Y-%m-%d').date()
        preferred_time = request.args.get('time', '')
    except (TypeError, ValueError):
        return jsonify({'status': 'error', 'message': 'Select a valid date, time and hospital.'}), 400
    if not hospital_id or preferred_time not in ALLOWED_RESCHEDULE_SLOTS:
        return jsonify({'status': 'error', 'message': 'Select a valid date, time and hospital.'}), 400
    hospital = Hospital.query.filter(
        Hospital.id == hospital_id,
        Hospital.verification_status != 'Rejected'
    ).first()
    if not hospital:
        return jsonify({'status': 'error', 'message': 'Selected hospital is unavailable.'}), 400
    booked = _slot_usage(hospital_id, preferred_date, preferred_time)
    return jsonify({'status': 'success', 'capacity': RESCHEDULE_SLOT_CAPACITY,
                    'booked': booked, 'remaining': max(0, RESCHEDULE_SLOT_CAPACITY - booked),
                    'full': booked >= RESCHEDULE_SLOT_CAPACITY})


@parent_bp.route('/reschedule/<int:record_id>', methods=['GET', 'POST'])
def reschedule(record_id):
    record = VaccinationRecord.query.get_or_404(record_id)
    child = Child.query.filter_by(id=record.child_id, parent_id=current_user.id).first_or_404()
    if record.status not in ('Upcoming', 'Missed'):
        flash('Only upcoming or missed vaccinations can be rescheduled.', 'warning')
        return redirect(url_for('parent.schedule', child_id=child.id))

    hospitals = Hospital.query.filter(
        Hospital.verification_status != 'Rejected'
    ).order_by(Hospital.id.asc()).all()

    today = date.today()
    month = today.month - 1 + 3
    year = today.year + month // 12
    month = month % 12 + 1
    last_allowed = date(year, month, min(today.day, calendar.monthrange(year, month)[1]))

    if request.method == 'POST':
        reason = request.form.get('reason', '').strip()
        pref_date_str = request.form.get('preferred_date', '')
        pref_time = request.form.get('preferred_time', 'Morning (9:00 AM - 12:00 PM)')
        hospital_id = request.form.get('hospital_id', type=int)
        try:
            pref_date = datetime.strptime(pref_date_str, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            flash('Please choose a valid preferred date.', 'danger')
            return render_template('parent/reschedule.html', record=record, child=child, hospitals=hospitals, min_date=today.isoformat(), max_date=last_allowed.isoformat())
        if pref_date < today or pref_date > last_allowed:
            flash(f'Preferred date must be between {today.strftime("%d %b %Y")} and {last_allowed.strftime("%d %b %Y")}.', 'danger')
            return render_template('parent/reschedule.html', record=record, child=child, hospitals=hospitals, min_date=today.isoformat(), max_date=last_allowed.isoformat())
        if not reason:
            flash('Please provide a reason for rescheduling.', 'danger')
            return render_template('parent/reschedule.html', record=record, child=child, hospitals=hospitals, min_date=today.isoformat(), max_date=last_allowed.isoformat())
        if pref_time not in ALLOWED_RESCHEDULE_SLOTS:
            flash('Please choose a valid time slot.', 'danger')
            return redirect(url_for('parent.reschedule', record_id=record.id))
        hospital = Hospital.query.filter(
            Hospital.id == hospital_id,
            Hospital.verification_status != 'Rejected'
        ).first()
        if not hospital:
            flash('Please choose an available hospital facility.', 'danger')
            return redirect(url_for('parent.reschedule', record_id=record.id))

        existing_pending = RescheduleRequest.query.filter_by(record_id=record.id, status='Pending').first()
        if existing_pending:
            flash('A reschedule request for this vaccination is already pending doctor review.', 'warning')
            return redirect(url_for('parent.schedule', child_id=child.id))

        res_req = RescheduleRequest(
            record_id=record.id,
            child_id=child.id,
            parent_id=current_user.id,
            hospital_id=hospital_id,
            reason=reason,
            preferred_date=pref_date,
            preferred_time=pref_time,
            status='Pending'
        )
        record.status = 'Pending Approval'
        db.session.add(res_req)
        try:
            db.session.flush()
            if not _reserve_slot_seat(res_req):
                db.session.rollback()
                flash('This slot is fully booked. Please choose another date, time or hospital.', 'warning')
                return redirect(url_for('parent.reschedule', record_id=record.id))
            db.session.add(Notification(
                parent_id=current_user.id,
                title="Reschedule Request Submitted",
                message=f"Reschedule request for {record.vaccine.name} ({child.name}) submitted. Waiting for doctor approval.",
                notification_type="Rescheduled"
            ))
            record_audit_log(
                'reschedule_requested',
                'reschedule_request',
                res_req.id,
                f'Requested {pref_date.isoformat()} ({pref_time}) at {hospital.name} for {record.vaccine.name}'
            )
            db.session.commit()
        except Exception:
            db.session.rollback()
            current_app.logger.exception('Failed to reserve reschedule slot')
            flash('The slot could not be reserved. Please refresh and try again.', 'danger')
            return redirect(url_for('parent.reschedule', record_id=record.id))

        flash("Reschedule request submitted successfully! A doctor will review your request.", "success")
        return redirect(url_for('parent.schedule', child_id=child.id))

    return render_template('parent/reschedule.html', record=record, child=child, hospitals=hospitals, min_date=today.isoformat(), max_date=last_allowed.isoformat())


@parent_bp.route('/growth-tracker/<int:child_id>', methods=['GET', 'POST'])
def growth_tracker(child_id):
    child = Child.query.filter_by(id=child_id, parent_id=current_user.id).first_or_404()
    today = date.today()
    if request.method == 'POST':
        try:
            rec_date = datetime.strptime(request.form.get('record_date', ''), '%Y-%m-%d').date()
            weight = float(request.form.get('weight_kg', '0'))
            height = float(request.form.get('height_cm', '0'))
            head_raw = request.form.get('head_circ_cm', '').strip()
            head_circ = float(head_raw) if head_raw else None
            if rec_date < child.dob or rec_date > today:
                raise ValueError('Measurement date must be between the child DOB and today.')
            if not (0.5 <= weight <= 120.0) or not (20.0 <= height <= 210.0) or (head_circ is not None and not (20.0 <= head_circ <= 70.0)):
                raise ValueError('Please enter realistic height, weight, and head circumference values.')
        except (ValueError, TypeError) as exc:
            flash(str(exc), 'danger')
            return redirect(url_for('parent.growth_tracker', child_id=child.id))

        age_months = (rec_date.year - child.dob.year) * 12 + rec_date.month - child.dob.month
        if rec_date.day < child.dob.day:
            age_months -= 1
        growth = GrowthRecord(
            child_id=child.id,
            record_date=rec_date,
            age_months=max(0, age_months),
            weight_kg=weight,
            height_cm=height,
            head_circ_cm=head_circ
        )
        db.session.add(growth)
        db.session.flush()
        record_audit_log('growth_recorded', 'growth_record', growth.id, f'Child {child.id}: {weight}kg, {height}cm')
        db.session.commit()
        flash('Growth measurement logged successfully!', 'success')
        return redirect(url_for('parent.growth_tracker', child_id=child.id))

    growth_history = GrowthRecord.query.filter_by(child_id=child.id).order_by(GrowthRecord.record_date.asc(), GrowthRecord.id.asc()).all()
    latest = growth_history[-1] if growth_history else None
    previous = growth_history[-2] if len(growth_history) > 1 else None
    dates_json = [g.record_date.strftime('%d %b %Y') for g in growth_history]
    ages_json = [g.age_months for g in growth_history]
    weights_json = [g.weight_kg for g in growth_history]
    heights_json = [g.height_cm for g in growth_history]
    return render_template(
        'parent/growth_tracker.html',
        child=child,
        growth_history=growth_history,
        latest=latest,
        previous=previous,
        dates_json=dates_json,
        ages_json=ages_json,
        weights_json=weights_json,
        heights_json=heights_json,
        today_date=today.isoformat()
    )


@parent_bp.route('/recommendations')
def recommendations():
    child_id = request.args.get('child_id', type=int)
    children = Child.query.filter_by(parent_id=current_user.id).all()
    selected = Child.query.filter_by(id=child_id, parent_id=current_user.id).first() if child_id else (children[0] if children else None)
    diet_plans = MotherDietPlan.query.filter_by(parent_id=current_user.id).order_by(MotherDietPlan.recommendation_date.desc(), MotherDietPlan.created_at.desc()).all()
    medical = MedicalRecommendation.query.filter_by(parent_id=current_user.id).order_by(MedicalRecommendation.recommendation_date.desc(), MedicalRecommendation.created_at.desc()).all()
    if selected:
        diet_plans = [x for x in diet_plans if x.child_id == selected.id]
        medical = [x for x in medical if x.child_id == selected.id]
    return render_template('parent/recommendations.html', children=children, selected_child=selected, diet_plans=diet_plans, medical_recommendations=medical)


@parent_bp.route('/hospitals')
def hospital_search():
    """Search ONLY Admin-verified hospitals and show real batch stock with freshness status."""
    query = request.args.get('search', '').strip()
    filter_type = request.args.get('type', 'all')

    hospitals_query = Hospital.query.filter_by(verification_status='Verified')
    if query:
        hospitals_query = hospitals_query.filter(
            (Hospital.name.ilike(f'%{query}%')) |
            (Hospital.location.ilike(f'%{query}%')) |
            (Hospital.village.ilike(f'%{query}%')) |
            (Hospital.city.ilike(f'%{query}%')) |
            (Hospital.district.ilike(f'%{query}%')) |
            (Hospital.pincode.ilike(f'%{query}%'))
        )
    if filter_type in ['Government', 'Private']:
        hospitals_query = hospitals_query.filter_by(hospital_type=filter_type)

    hospitals = hospitals_query.order_by(Hospital.name.asc()).all()

    hospital_data = []
    for h in hospitals:
        avail_summary = get_vaccine_availability_summary(h.id)
        verified_doses = sum(v['verified_available'] for v in avail_summary.values())
        latest_update = max((v['last_updated'] for v in avail_summary.values() if v['last_updated']), default=None)
        any_stale = any(v['has_stale'] for v in avail_summary.values())
        hospital_data.append({
            'hospital': h,
            'verified_stock_count': verified_doses,
            'availability': list(avail_summary.values()),
            'latest_update': latest_update,
            'any_stale': any_stale
        })

    return render_template('parent/hospital_search.html', hospital_data=hospital_data, query=query, filter_type=filter_type)


@parent_bp.route('/report-hospital/<int:hospital_id>', methods=['POST'])
def report_hospital_issue(hospital_id):
    hospital = Hospital.query.get_or_404(hospital_id)
    issue_type = request.form.get('issue_type', 'Incorrect Contact / Address').strip()
    description = request.form.get('description', '').strip()
    if not description:
        flash('Please describe the incorrect information.', 'danger')
        return redirect(url_for('parent.hospital_search'))

    role = current_user.__class__.__name__.lower() if current_user.is_authenticated else 'anonymous'
    uid = getattr(current_user, 'id', None) if current_user.is_authenticated else None
    report = HospitalIssueReport(
        hospital_id=hospital.id,
        reporter_role=role,
        reporter_id=uid,
        issue_type=issue_type,
        description=description,
        status='Open'
    )
    db.session.add(report)
    record_audit_log('hospital_issue_reported', 'hospital', hospital.id, f'{issue_type}: {description[:120]}')
    db.session.commit()
    flash(f'Thank you! Issue report submitted for {hospital.name} and queued for admin review.', 'success')
    return redirect(url_for('parent.hospital_search'))


@parent_bp.route('/cost-comparison')
def cost_comparison():
    vaccines = Vaccine.query.order_by(Vaccine.age_days.asc()).all()
    hospitals = Hospital.query.filter(
        Hospital.verification_status != 'Rejected'
    ).order_by(Hospital.id.asc()).all()

    free_count = sum(1 for v in vaccines if v.govt_cost == 0)
    paid_count = len(vaccines) - free_count
    total_private_cost = sum(v.private_cost or 0 for v in vaccines if v.is_mandatory)
    total_govt_cost = sum(v.govt_cost or 0 for v in vaccines if v.is_mandatory)
    estimated_savings = max(0, int(round(total_private_cost - total_govt_cost)))

    return render_template(
        'parent/cost_comparison.html',
        vaccines=vaccines,
        hospitals=hospitals,
        free_count=free_count,
        paid_count=paid_count,
        estimated_savings=estimated_savings
    )


@parent_bp.route('/qr-card/<int:child_id>')
def qr_card(child_id):
    child = Child.query.filter_by(id=child_id, parent_id=current_user.id).first_or_404()
    sync_child_overdue_records(child.id)
    qr_missing = bool(child.qr_card and not os.path.exists(os.path.join(current_app.root_path, 'static', child.qr_card.qr_code_path)))
    is_legacy_token = bool(child.qr_card and (child.qr_card.card_hash or '').startswith('KB-QR-'))
    if not child.qr_card or qr_missing or is_legacy_token:
        generate_qr_card(child, current_app.config['QR_FOLDER'])

    records = VaccinationRecord.query.filter_by(child_id=child.id).all()
    completed_records = [r for r in records if r.status == 'Completed']
    pending_records = [r for r in records if r.status in ['Upcoming', 'Missed', 'Pending Approval']]
    verify_url = url_for('qr.verify_card', token=child.qr_card.card_hash, _external=True) if child.qr_card else ''

    return render_template(
        'parent/qr_card.html',
        child=child,
        completed_records=completed_records,
        pending_records=pending_records,
        verify_url=verify_url
    )


@parent_bp.route('/qr-card/<int:child_id>/regenerate', methods=['POST'])
def regenerate_qr_card(child_id):
    child = Child.query.filter_by(id=child_id, parent_id=current_user.id).first_or_404()
    generate_qr_card(child, current_app.config['QR_FOLDER'], force_rotate=True)
    record_audit_log('qr_card_rotated', 'child', child.id, 'Parent rotated QR verification token', commit=True)
    flash('QR verification token rotated successfully. Previous QR links are now revoked.', 'success')
    return redirect(url_for('parent.qr_card', child_id=child.id))


@parent_bp.route('/download-pdf/<int:child_id>')
def download_pdf(child_id):
    child = Child.query.filter_by(id=child_id, parent_id=current_user.id).first_or_404()
    rel_path = generate_pdf_vaccination_report(child, current_app.config['PDF_FOLDER'])
    filename = os.path.basename(rel_path)
    return send_from_directory(current_app.config['PDF_FOLDER'], filename, as_attachment=True)


@parent_bp.route('/notifications')
def notifications():
    notifs = Notification.query.filter_by(parent_id=current_user.id).order_by(Notification.created_at.desc()).all()
    for n in notifs:
        n.is_read = True
    db.session.commit()
    return render_template('parent/notifications.html', notifications=notifs)


@parent_bp.route('/nearby-hospitals', methods=['GET'])
@login_required
def nearby_hospitals():
    query = request.args.get('q', '').strip()
    hospitals_q = Hospital.query.filter_by(verification_status='Verified')
    if query:
        hospitals_q = hospitals_q.filter(
            (Hospital.name.ilike(f'%{query}%')) |
            (Hospital.location.ilike(f'%{query}%')) |
            (Hospital.village.ilike(f'%{query}%')) |
            (Hospital.city.ilike(f'%{query}%')) |
            (Hospital.district.ilike(f'%{query}%')) |
            (Hospital.pincode.ilike(f'%{query}%'))
        )
    hospitals = hospitals_q.order_by(Hospital.name.asc()).all()
    results = []

    for hospital in hospitals:
        avail_summary = get_vaccine_availability_summary(hospital.id)
        vaccines = []

        for vac_id, info in avail_summary.items():
            v = info['vaccine']
            vaccines.append({
                'id': v.id,
                'name': v.name,
                'dose': v.dose,
                'disease_prevented': v.disease_prevented,
                'stock_quantity': info['verified_available'],
                'reserved_quantity': info['reserved'],
                'status_label': info['status_label'],
                'last_updated': info['last_updated'].strftime('%d %b %Y %H:%M UTC') if info['last_updated'] else 'Never',
                'available': info['verified_available'] > 0
            })

        vaccines.sort(key=lambda x: x['name'])

        results.append({
            'id': hospital.id,
            'name': hospital.name,
            'hospital_type': hospital.hospital_type,
            'verification_status': hospital.verification_status,
            'location': hospital.location,
            'village': hospital.village,
            'city': hospital.city,
            'district': hospital.district,
            'pincode': hospital.pincode,
            'contact_number': hospital.contact_number,
            'timings': hospital.timings,
            'vaccines': vaccines
        })

    return jsonify({'status': 'success', 'hospitals': results})
