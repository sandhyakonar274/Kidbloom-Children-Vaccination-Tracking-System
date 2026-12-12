import os
from datetime import datetime, date
from flask import Blueprint, render_template, request, redirect, url_for, flash, current_app
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename
from sqlalchemy import or_
from models import (
    db, Doctor, Parent, VaccinationRecord, RescheduleRequest, Child,
    HospitalInventory, InventoryBatch, StockMovement, Appointment,
    Vaccine, Notification, MotherDietPlan, MedicalRecommendation, RescheduleSlotSeat
)
from utils import allowed_image_file, sync_child_overdue_records, sync_overdue_records, record_audit_log
from services.inventory_service import add_or_update_batch, administer_dose_for_appointment

doctor_bp = Blueprint('doctor', __name__, url_prefix='/doctor')


@doctor_bp.before_request
@login_required
def check_doctor_role():
    if not isinstance(current_user, Doctor):
        flash("Access denied. Doctor login required.", "danger")
        return redirect(url_for('auth.doctor_login'))
    if not current_user.is_active or current_user.hospital_approval_status != 'Approved':
        flash("Your doctor account has been deactivated or awaits hospital approval.", "danger")
        return redirect(url_for('auth.doctor_login'))


def _parse_date(value, field_name, required=True):
    if not value and not required:
        return None
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()
    except (TypeError, ValueError):
        raise ValueError(f'Please enter a valid {field_name}.')


def _notify_parent(parent_id, title, message, kind='General'):
    db.session.add(Notification(parent_id=parent_id, title=title, message=message, notification_type=kind))
    try:
        parent = db.session.get(Parent, parent_id)
        if parent:
            from services.sms_service import dispatch_sms
            dispatch_sms(parent.phone, f'{title}: {message}', parent_id=parent.id, notification_type=kind)
    except Exception:
        current_app.logger.exception('Unable to dispatch parent SMS notification (parent_id=%s)', parent_id)


@doctor_bp.route('/dashboard')
def dashboard():
    sync_overdue_records()
    today = date.today()
    hospital_id = current_user.hospital_id
    completed = VaccinationRecord.query.filter_by(status='Completed').count()
    missed = VaccinationRecord.query.filter_by(status='Missed').count()
    pending_approvals = VaccinationRecord.query.filter_by(status='Pending Approval').count()

    resched_q = RescheduleRequest.query.filter_by(status='Pending')
    appt_q = Appointment.query.filter_by(status='Confirmed')
    if hospital_id:
        resched_q = resched_q.filter(or_(RescheduleRequest.hospital_id == hospital_id, RescheduleRequest.hospital_id.is_(None)))
        appt_q = appt_q.filter_by(hospital_id=hospital_id)

    pending_reschedules = resched_q.count()
    confirmed_appointments = appt_q.count()
    total_children = Child.query.count()
    total_parents = Parent.query.count()
    recommendations_count = MotherDietPlan.query.count() + MedicalRecommendation.query.count()
    recent_records = (
        VaccinationRecord.query
        .filter(VaccinationRecord.status != 'Upcoming')
        .order_by(VaccinationRecord.due_date.desc(), VaccinationRecord.id.desc())
        .limit(8)
        .all()
    )
    return render_template(
        'doctor/dashboard.html',
        total_children=total_children,
        total_parents=total_parents,
        completed_count=completed,
        missed_count=missed,
        pending_approvals_count=pending_approvals,
        pending_reschedules_count=pending_reschedules,
        confirmed_appointments_count=confirmed_appointments,
        recommendations_count=recommendations_count,
        recent_records=recent_records
    )


@doctor_bp.route('/appointments')
def appointments():
    """Hospital-linked appointments queue for clinical vaccine administration."""
    q = Appointment.query
    if current_user.hospital_id:
        q = q.filter_by(hospital_id=current_user.hospital_id)
    appts = q.filter(Appointment.status.in_(['Confirmed', 'Requested', 'Completed'])).order_by(Appointment.appointment_date.asc()).all()
    return render_template('doctor/appointments.html', appointments=appts, now_date=date.today().isoformat())


@doctor_bp.route('/appointment/<int:appointment_id>/administer', methods=['POST'])
def administer_appointment(appointment_id):
    appt = Appointment.query.get_or_404(appointment_id)
    if current_user.hospital_id and appt.hospital_id != current_user.hospital_id:
        flash('Access denied: appointment belongs to another hospital.', 'danger')
        return redirect(url_for('doctor.appointments'))
    try:
        given_date = _parse_date(request.form.get('given_date') or date.today().isoformat(), 'administration date')
        if given_date > date.today():
            raise ValueError('Administration date cannot be in the future.')
        notes = request.form.get('doctor_notes', '').strip() or None
        batch = administer_dose_for_appointment(appt, current_user, given_date, doctor_notes=notes)
        _notify_parent(
            appt.parent_id,
            'Vaccination Administered',
            f"{appt.vaccine.name} for {appt.child.name} (Batch {batch.batch_number}) was administered by Dr. {current_user.name}.",
            'Approval'
        )
        db.session.commit()
        flash(f'{appt.vaccine.name} administered to {appt.child.name}; batch {batch.batch_number} updated.', 'success')
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), 'danger')
    return redirect(url_for('doctor.appointments'))


@doctor_bp.route('/children')
def children():
    query = request.args.get('search', '').strip()
    if query:
        filters = [Child.name.ilike(f'%{query}%'), Parent.name.ilike(f'%{query}%')]
        if query.isdigit():
            filters.append(Child.id == int(query))
        children_list = Child.query.join(Parent).filter(or_(*filters)).order_by(Child.name.asc()).all()
    else:
        children_list = Child.query.order_by(Child.name.asc()).all()
    return render_template('doctor/children.html', children=children_list, query=query)


@doctor_bp.route('/child/<int:child_id>')
def child_records(child_id):
    child = Child.query.get_or_404(child_id)
    sync_child_overdue_records(child.id)
    records = VaccinationRecord.query.filter_by(child_id=child.id).order_by(VaccinationRecord.due_date.asc()).all()
    growth = child.growth_records
    return render_template(
        'doctor/child_records.html',
        child=child,
        records=records,
        growth_history=growth,
        now_date=date.today().isoformat()
    )


@doctor_bp.route('/approvals')
def approvals():
    sync_overdue_records()
    pending_vaccines = VaccinationRecord.query.filter(
        VaccinationRecord.status.in_(['Pending Approval', 'Missed'])
    ).order_by(VaccinationRecord.due_date.asc()).all()
    resched_q = RescheduleRequest.query.filter_by(status='Pending')
    if current_user.hospital_id:
        resched_q = resched_q.filter(or_(RescheduleRequest.hospital_id == current_user.hospital_id, RescheduleRequest.hospital_id.is_(None)))
    reschedule_requests = resched_q.order_by(RescheduleRequest.created_at.desc()).all()
    upcoming_vaccines = VaccinationRecord.query.filter_by(status='Upcoming').order_by(VaccinationRecord.due_date.asc()).limit(25).all()
    return render_template(
        'doctor/approvals.html',
        pending_vaccines=pending_vaccines,
        reschedule_requests=reschedule_requests,
        upcoming_vaccines=upcoming_vaccines,
        now_date=date.today().isoformat()
    )


@doctor_bp.route('/approve-vaccine/<int:record_id>', methods=['POST'])
def approve_vaccine(record_id):
    record = VaccinationRecord.query.get_or_404(record_id)
    next_url = request.form.get('next') or url_for('doctor.approvals')
    if record.status == 'Upcoming' and record.due_date > date.today():
        flash('Vaccines cannot be recorded before their scheduled due date.', 'warning')
        return redirect(next_url)
    try:
        given_date = _parse_date(request.form.get('given_date') or date.today().isoformat(), 'vaccination date')
    except ValueError as exc:
        flash(str(exc), 'danger')
        return redirect(next_url)
    if given_date > date.today():
        flash('Vaccination date cannot be in the future.', 'danger')
        return redirect(next_url)

    if 'proof_image' in request.files:
        file = request.files['proof_image']
        if file and file.filename:
            if not allowed_image_file(file.filename):
                flash('Invalid proof image format. Allowed: PNG, JPG, JPEG, WEBP.', 'danger')
                return redirect(next_url)
            safe_name = secure_filename(file.filename)
            ext = safe_name.rsplit('.', 1)[-1].lower()
            proof_filename = f"proof_rec_{record.id}_{datetime.now().strftime('%Y%m%d%H%M%S')}.{ext}"
            file.save(os.path.join(current_app.config['UPLOAD_FOLDER'], proof_filename))
            record.proof_image = proof_filename

    was_already_completed = (record.status == 'Completed')
    record.status = 'Completed'
    record.given_date = given_date
    record.doctor_id = current_user.id
    record.hospital_id = current_user.hospital_id
    record.doctor_notes = request.form.get('doctor_notes', '').strip() or None

    # Deduct 1 dose from verified batch inventory if tracked (prevents negative stock), falling back to legacy summary row if present
    if not was_already_completed and current_user.hospital_id:
        today = date.today()
        batch = InventoryBatch.query.filter(
            InventoryBatch.hospital_id == current_user.hospital_id,
            InventoryBatch.vaccine_id == record.vaccine_id,
            InventoryBatch.is_active.is_(True),
            InventoryBatch.verification_status == 'Verified',
            InventoryBatch.expiry_date >= today,
            InventoryBatch.available_quantity >= 1
        ).order_by(InventoryBatch.expiry_date.asc()).first()
        if batch:
            batch.available_quantity -= 1
            batch.administered_quantity += 1
            batch.last_updated = datetime.utcnow()
            record.batch_number = batch.batch_number
            db.session.add(StockMovement(
                batch_id=batch.id,
                hospital_id=current_user.hospital_id,
                vaccine_id=record.vaccine_id,
                movement_type='Administered',
                quantity_delta=-1,
                balance_after=batch.available_quantity,
                actor_role='doctor',
                actor_id=current_user.id,
                actor_name=current_user.name,
                reference_type='vaccination_record',
                reference_id=record.id,
                notes=f'Verified vaccine administration for child KB-{record.child_id:05d}'
            ))
        else:
            inv = HospitalInventory.query.filter_by(
                hospital_id=current_user.hospital_id,
                vaccine_id=record.vaccine_id
            ).first()
            if inv and inv.stock_quantity > 0:
                inv.stock_quantity -= 1
                inv.last_updated = datetime.utcnow()

    _notify_parent(
        record.child.parent_id,
        'Vaccination Completed',
        f"{record.vaccine.name} for {record.child.name} was verified and marked completed by Dr. {current_user.name}.",
        'Approval'
    )
    record_audit_log(
        'vaccine_verified_completed',
        'vaccination_record',
        record.id,
        f'Child KB-{record.child_id:05d} ({record.vaccine.name}) marked Completed on {given_date.isoformat()}'
    )
    db.session.commit()
    flash(f'{record.vaccine.name} marked Completed for {record.child.name}.', 'success')
    return redirect(next_url)


@doctor_bp.route('/reject-vaccine/<int:record_id>', methods=['POST'])
def reject_vaccine(record_id):
    record = VaccinationRecord.query.get_or_404(record_id)
    reason = request.form.get('reason', '').strip() or 'Verification details insufficient. Please visit the clinic.'
    record.status = 'Missed' if record.due_date < date.today() else 'Upcoming'
    record.doctor_id = current_user.id
    record.doctor_notes = f'Rejected: {reason}'
    _notify_parent(
        record.child.parent_id,
        'Vaccination Verification Update',
        f"{record.vaccine.name} for {record.child.name} was not approved. Reason: {reason}",
        'Approval'
    )
    record_audit_log(
        'vaccine_verification_rejected',
        'vaccination_record',
        record.id,
        f'Child KB-{record.child_id:05d} ({record.vaccine.name}) rejected: {reason}'
    )
    db.session.commit()
    flash('Vaccination verification rejected and parent notified.', 'info')
    return redirect(url_for('doctor.approvals'))


def _notify_reschedule_parent_after_commit(res_req, title, message):
    try:
        parent = db.session.get(Parent, res_req.parent_id)
        if parent:
            from services.sms_service import dispatch_sms
            details = f"{title}: {message} Slot: {res_req.preferred_time} on {res_req.preferred_date.strftime('%d %b %Y')}."
            if res_req.hospital:
                details += f" Hospital: {res_req.hospital.name}."
            ok, detail = dispatch_sms(parent.phone, details, parent_id=parent.id,
                                      notification_type='Rescheduled')
            if current_app.config.get('SMS_MODE', 'SIMULATED').upper() != 'LIVE':
                return False, 'SMS is simulated in this configuration; no real message was sent.'
            if not ok:
                current_app.logger.warning('Reschedule SMS failed for request %s: %s', res_req.id, detail)
            return ok, detail
    except Exception:
        current_app.logger.exception('Unable to dispatch reschedule SMS (request_id=%s)', res_req.id)
    return False, 'SMS could not be dispatched.'


def _add_reschedule_notification(res_req, title, message):
    db.session.add(Notification(parent_id=res_req.parent_id, title=title, message=message,
                                notification_type='Rescheduled'))


def _validate_reschedule(req):
    today = date.today()
    import calendar
    month = today.month - 1 + 3
    year = today.year + month // 12
    month = month % 12 + 1
    max_date = date(year, month, min(today.day, calendar.monthrange(year, month)[1]))
    return today, max_date, today <= req.preferred_date <= max_date


@doctor_bp.route('/approve-reschedule/<int:request_id>', methods=['POST'])
def approve_reschedule(request_id):
    res_req = RescheduleRequest.query.get_or_404(request_id)
    if current_user.hospital_id and res_req.hospital_id and res_req.hospital_id != current_user.hospital_id:
        flash('Access denied: reschedule request belongs to another hospital.', 'danger')
        return redirect(url_for('doctor.reschedule_requests'))
    if res_req.status != 'Pending':
        flash('This reschedule request has already been processed.', 'warning')
        return redirect(url_for('doctor.approvals'))
    today, max_date, valid = _validate_reschedule(res_req)
    if not valid:
        res_req.status = 'Rejected'
        res_req.doctor_id = current_user.id
        res_req.doctor_remarks = 'Requested date is outside the allowed 3-month window.'
        record = res_req.vaccination_record
        record.status = 'Missed' if record.due_date < today else 'Upcoming'
        title = 'Reschedule Request Rejected'
        message = f"The requested date for {record.vaccine.name} for {res_req.child.name} is outside the allowed window."
        _add_reschedule_notification(res_req, title, message)
        record_audit_log('reschedule_rejected_auto', 'reschedule_request', res_req.id, 'Outside 3-month window')
        db.session.commit()
        _notify_reschedule_parent_after_commit(res_req, title, message)
        RescheduleSlotSeat.query.filter_by(request_id=res_req.id).delete(synchronize_session=False)
        db.session.commit()
        flash('Invalid reschedule request rejected; parent notification attempted.', 'danger')
        return redirect(url_for('doctor.approvals'))

    res_req.status = 'Approved'
    res_req.doctor_id = current_user.id
    res_req.doctor_remarks = request.form.get('doctor_remarks', '').strip() or 'Approved by doctor.'
    record = res_req.vaccination_record
    record.due_date = res_req.preferred_date
    record.status = 'Upcoming'
    record.given_date = None
    record.doctor_id = current_user.id
    title = 'Reschedule Request Approved'
    message = f"{record.vaccine.name} for {res_req.child.name} has been rescheduled to {res_req.preferred_date.strftime('%d %b %Y')}."
    _add_reschedule_notification(res_req, title, message)
    record_audit_log(
        'reschedule_approved',
        'reschedule_request',
        res_req.id,
        f'Approved {record.vaccine.name} for child KB-{res_req.child_id:05d} to {res_req.preferred_date.isoformat()}'
    )
    db.session.commit()
    sms_ok, sms_detail = _notify_reschedule_parent_after_commit(res_req, title, message)
    flash(
        f'Reschedule approved for {res_req.child.name}. ' + ('SMS sent to provider.' if sms_ok else 'SMS not confirmed: ' + str(sms_detail)),
        'success' if sms_ok else 'warning'
    )
    return redirect(url_for('doctor.reschedule_requests'))


@doctor_bp.route('/reject-reschedule/<int:request_id>', methods=['POST'])
def reject_reschedule(request_id):
    res_req = RescheduleRequest.query.get_or_404(request_id)
    if current_user.hospital_id and res_req.hospital_id and res_req.hospital_id != current_user.hospital_id:
        flash('Access denied: reschedule request belongs to another hospital.', 'danger')
        return redirect(url_for('doctor.reschedule_requests'))
    if res_req.status != 'Pending':
        flash('This reschedule request has already been processed.', 'warning')
        return redirect(url_for('doctor.approvals'))
    res_req.status = 'Rejected'
    res_req.doctor_id = current_user.id
    res_req.doctor_remarks = request.form.get('doctor_remarks', '').strip() or 'Request rejected by doctor.'
    record = res_req.vaccination_record
    record.status = 'Missed' if record.due_date < date.today() else 'Upcoming'
    title = 'Reschedule Request Rejected'
    message = f"Reschedule request for {record.vaccine.name} for {res_req.child.name} was rejected. {res_req.doctor_remarks}"
    _add_reschedule_notification(res_req, title, message)
    record_audit_log('reschedule_rejected', 'reschedule_request', res_req.id, res_req.doctor_remarks)
    db.session.commit()
    sms_ok, sms_detail = _notify_reschedule_parent_after_commit(res_req, title, message)
    RescheduleSlotSeat.query.filter_by(request_id=res_req.id).delete(synchronize_session=False)
    db.session.commit()
    flash(
        'Reschedule request rejected; original schedule remains active. ' + ('SMS sent to provider.' if sms_ok else 'SMS not confirmed: ' + str(sms_detail)),
        'info'
    )
    return redirect(url_for('doctor.reschedule_requests'))


@doctor_bp.route('/reschedule-requests')
def reschedule_requests():
    q = RescheduleRequest.query
    if current_user.hospital_id:
        q = q.filter(or_(RescheduleRequest.hospital_id == current_user.hospital_id, RescheduleRequest.hospital_id.is_(None)))
    requests_list = q.order_by(RescheduleRequest.created_at.desc()).all()
    return render_template('doctor/reschedule_requests.html', requests=requests_list, doctor=current_user)


@doctor_bp.route('/retry-reschedule-notification/<int:request_id>', methods=['POST'])
def retry_reschedule_notification(request_id):
    res_req = RescheduleRequest.query.get_or_404(request_id)
    if current_user.hospital_id and res_req.hospital_id and res_req.hospital_id != current_user.hospital_id:
        flash('Access denied.', 'danger')
        return redirect(url_for('doctor.reschedule_requests'))
    if res_req.status not in ('Approved', 'Rejected'):
        flash('Only processed reschedule requests can have SMS notifications retried.', 'warning')
        return redirect(url_for('doctor.reschedule_requests'))
    record = res_req.vaccination_record
    title = f'Reschedule Request {res_req.status}'
    if res_req.status == 'Approved':
        message = f"{record.vaccine.name} for {res_req.child.name} has been rescheduled to {res_req.preferred_date.strftime('%d %b %Y')}."
    else:
        message = f"Reschedule request for {record.vaccine.name} for {res_req.child.name} was rejected. {res_req.doctor_remarks or ''}"
    sms_ok, sms_detail = _notify_reschedule_parent_after_commit(res_req, title, message)
    flash(
        f'Notification retry for {res_req.child.name}: ' + ('SMS accepted by provider.' if sms_ok else 'SMS delivery status: ' + str(sms_detail)),
        'success' if sms_ok else 'warning'
    )
    return redirect(url_for('doctor.reschedule_requests'))


@doctor_bp.route('/handle-rescheduling-request/<int:request_id>/<action>', methods=['POST'])
def handle_rescheduling_request(request_id, action):
    if action == 'approve':
        return approve_reschedule(request_id)
    if action == 'reject':
        return reject_reschedule(request_id)
    flash('Invalid reschedule action.', 'danger')
    return redirect(url_for('doctor.reschedule_requests'))


@doctor_bp.route('/recommendations', methods=['GET', 'POST'])
def recommendations():
    children = Child.query.order_by(Child.name.asc()).all()
    today = date.today()
    if request.method == 'POST':
        kind = request.form.get('kind')
        child = db.session.get(Child, request.form.get('child_id', type=int))
        if not child:
            flash('Please select a valid child.', 'danger')
            return redirect(url_for('doctor.recommendations'))
        if kind == 'diet':
            plan = MotherDietPlan(
                parent_id=child.parent_id, child_id=child.id, doctor_id=current_user.id,
                recommendation_date=today,
                general_recommendations=request.form.get('general_recommendations', '').strip(),
                breakfast=request.form.get('breakfast', '').strip(), mid_morning=request.form.get('mid_morning', '').strip(),
                lunch=request.form.get('lunch', '').strip(), evening_snack=request.form.get('evening_snack', '').strip(),
                dinner=request.form.get('dinner', '').strip(), foods_to_include=request.form.get('foods_to_include', '').strip(),
                foods_to_avoid=request.form.get('foods_to_avoid', '').strip(), hydration=request.form.get('hydration', '').strip(),
                additional_notes=request.form.get('additional_notes', '').strip()
            )
            db.session.add(plan)
            _notify_parent(child.parent_id, 'New Personalized Diet Plan', f'Dr. {current_user.name} added a personalized diet plan for {child.name}.', 'Recommendation')
            record_audit_log('diet_plan_created', 'child', child.id, f'Diet plan issued for {child.name}')
            flash('Personalized diet plan saved and shared with the parent.', 'success')
        elif kind == 'medical':
            purpose = request.form.get('purpose', '').strip()
            dosage = request.form.get('dosage_instructions', '').strip()
            frequency = request.form.get('frequency', '').strip()
            duration = request.form.get('duration', '').strip()
            if not all([purpose, dosage, frequency, duration]):
                flash('Purpose, dosage/instructions, frequency, and duration are required.', 'danger')
                return redirect(url_for('doctor.recommendations'))
            try:
                start_date = _parse_date(request.form.get('start_date'), 'start date', False)
                end_date = _parse_date(request.form.get('end_date'), 'end date', False)
            except ValueError as exc:
                flash(str(exc), 'danger')
                return redirect(url_for('doctor.recommendations'))
            if (start_date and start_date < today) or (end_date and end_date < today):
                flash('Start and end dates cannot be in the past.', 'danger')
                return redirect(url_for('doctor.recommendations'))
            if start_date and end_date and end_date < start_date:
                flash('End date cannot be before start date.', 'danger')
                return redirect(url_for('doctor.recommendations'))
            med = MedicalRecommendation(
                parent_id=child.parent_id, child_id=child.id, doctor_id=current_user.id,
                recommendation_date=today, title='Medical recommendation',
                medicine_name=request.form.get('medicine_name', '').strip() or None, purpose=purpose,
                dosage_instructions=dosage, frequency=frequency, duration=duration, start_date=start_date,
                end_date=end_date, additional_instructions=request.form.get('additional_instructions', '').strip(),
                doctor_notes=request.form.get('doctor_notes', '').strip()
            )
            db.session.add(med)
            _notify_parent(child.parent_id, 'New Doctor Medical Recommendation', f'Dr. {current_user.name} added a medical recommendation for {child.name}.', 'Recommendation')
            record_audit_log('medical_recommendation_created', 'child', child.id, f'Medical recommendation issued for {child.name}')
            flash('Doctor-provided medical recommendation saved and shared with the parent.', 'success')
        else:
            flash('Invalid recommendation type.', 'danger')
            return redirect(url_for('doctor.recommendations'))
        db.session.commit()
        return redirect(url_for('doctor.recommendations'))

    diet_plans = MotherDietPlan.query.order_by(MotherDietPlan.recommendation_date.desc()).limit(20).all()
    medical = MedicalRecommendation.query.order_by(MedicalRecommendation.recommendation_date.desc()).limit(20).all()
    return render_template(
        'doctor/recommendations.html',
        children=children,
        diet_plans=diet_plans,
        medical_recommendations=medical,
        today=today.isoformat()
    )


@doctor_bp.route('/inventory', methods=['GET', 'POST'])
def inventory():
    """Hospital-scoped batch stock viewer & updates for the doctor's linked hospital."""
    if not current_user.hospital_id:
        flash('Your doctor account is not linked to a hospital yet.', 'warning')
        return redirect(url_for('doctor.dashboard'))

    hospital_id = current_user.hospital_id
    if request.method == 'POST':
        vaccine_id = request.form.get('vaccine_id', type=int)
        manufacturer = request.form.get('manufacturer', '').strip()
        batch_number = request.form.get('batch_number', '').strip()
        new_quantity = request.form.get('quantity', type=int)
        expiry_str = request.form.get('expiry_date', '').strip()
        if not vaccine_id or not db.session.get(Vaccine, vaccine_id):
            flash('Please select a valid vaccine.', 'danger')
            return redirect(url_for('doctor.inventory'))
        try:
            expiry = _parse_date(expiry_str, 'expiry date', True)
            add_or_update_batch(
                hospital_id=hospital_id,
                vaccine_id=vaccine_id,
                manufacturer=manufacturer,
                batch_number=batch_number,
                new_available_qty=new_quantity,
                expiry_date=expiry,
                received_date=date.today(),
                actor_role='doctor',
                actor_id=current_user.id,
                actor_name=current_user.name,
                verification_status='Verified'
            )
            db.session.commit()
            flash('Batch inventory updated and logged.', 'success')
        except (ValueError, TypeError) as exc:
            db.session.rollback()
            flash(str(exc), 'danger')
        return redirect(url_for('doctor.inventory'))

    batches = InventoryBatch.query.filter_by(hospital_id=hospital_id).order_by(InventoryBatch.expiry_date.asc()).all()
    vaccines = Vaccine.query.order_by(Vaccine.age_days.asc()).all()
    stale_days = current_app.config.get('STOCK_STALE_DAYS', 7)
    return render_template('doctor/inventory.html', batches=batches, vaccines=vaccines, stale_days=stale_days)


@doctor_bp.route('/reports')
def reports():
    q = VaccinationRecord.query
    if current_user.hospital_id:
        q = q.filter(or_(VaccinationRecord.hospital_id == current_user.hospital_id, VaccinationRecord.doctor_id == current_user.id))
    records = q.order_by(VaccinationRecord.due_date.desc()).all()
    return render_template('doctor/reports.html', records=records)
