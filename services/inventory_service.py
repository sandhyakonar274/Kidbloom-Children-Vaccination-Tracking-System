"""Hospital batch-level vaccine inventory, atomic reservations, and stock movement ledger."""
from datetime import datetime, date
from flask import current_app
from models import (
    db, Hospital, Vaccine, InventoryBatch, StockMovement,
    VaccinationRecord, Notification
)
from utils import record_audit_log


def _stale_days():
    try:
        return int(current_app.config.get('STOCK_STALE_DAYS', 7))
    except RuntimeError:
        return 7


def get_vaccine_availability_summary(hospital_id, vaccine_id=None):
    """
    Aggregate verified, non-expired, non-stale stock per vaccine for a hospital.
    Returns a dict keyed by vaccine_id with transparent freshness & confirmation labels.
    """
    today = date.today()
    stale_days = _stale_days()
    query = InventoryBatch.query.filter_by(hospital_id=hospital_id, is_active=True)
    if vaccine_id is not None:
        query = query.filter_by(vaccine_id=vaccine_id)

    batches = query.order_by(InventoryBatch.expiry_date.asc()).all()
    summary = {}
    for b in batches:
        entry = summary.setdefault(b.vaccine_id, {
            'vaccine': b.vaccine,
            'verified_available': 0,
            'unverified_or_stale': 0,
            'reserved': 0,
            'administered': 0,
            'expired': 0,
            'last_updated': b.last_updated,
            'has_stale': False,
            'status_label': 'Unavailable',
            'batches': []
        })
        entry['batches'].append(b)
        if b.last_updated and (entry['last_updated'] is None or b.last_updated > entry['last_updated']):
            entry['last_updated'] = b.last_updated

        entry['reserved'] += b.reserved_quantity
        entry['administered'] += b.administered_quantity

        if b.is_expired:
            entry['expired'] += b.available_quantity
        elif b.verification_status != 'Verified' or b.is_stale(stale_days):
            entry['unverified_or_stale'] += b.available_quantity
            entry['has_stale'] = True
        else:
            entry['verified_available'] += b.available_quantity

    for entry in summary.values():
        if entry['verified_available'] > 0:
            entry['status_label'] = 'Verified Available'
        elif entry['unverified_or_stale'] > 0 or entry['has_stale']:
            entry['status_label'] = 'Availability not confirmed'
        elif entry['expired'] > 0:
            entry['status_label'] = 'Expired'
        else:
            entry['status_label'] = 'Unavailable'
    return summary


def add_or_update_batch(hospital_id, vaccine_id, manufacturer, batch_number,
                        new_available_qty, expiry_date, received_date,
                        actor_role, actor_id, actor_name,
                        verification_status='Verified', notes=None):
    """Create or update an InventoryBatch with explicit non-negative stock and StockMovement ledger."""
    if new_available_qty is None or int(new_available_qty) < 0:
        raise ValueError('Available quantity must be 0 or greater.')
    new_available_qty = int(new_available_qty)
    if not manufacturer or not batch_number:
        raise ValueError('Manufacturer and batch number are required.')
    if not expiry_date:
        raise ValueError('Expiry date is required.')

    batch = InventoryBatch.query.filter_by(
        hospital_id=hospital_id,
        vaccine_id=vaccine_id,
        batch_number=batch_number.strip()
    ).first()

    effective_status = 'Expired' if expiry_date < date.today() else verification_status
    now = datetime.utcnow()

    if batch:
        delta = new_available_qty - batch.available_quantity
        batch.manufacturer = manufacturer.strip()
        batch.available_quantity = new_available_qty
        batch.expiry_date = expiry_date
        batch.received_date = received_date or batch.received_date
        batch.last_updated = now
        batch.updated_by_role = actor_role
        batch.updated_by_id = actor_id
        batch.updated_by_name = actor_name
        batch.verification_status = effective_status
        movement_type = 'Adjustment'
    else:
        delta = new_available_qty
        batch = InventoryBatch(
            hospital_id=hospital_id,
            vaccine_id=vaccine_id,
            manufacturer=manufacturer.strip(),
            batch_number=batch_number.strip(),
            available_quantity=new_available_qty,
            reserved_quantity=0,
            administered_quantity=0,
            expiry_date=expiry_date,
            received_date=received_date or date.today(),
            last_updated=now,
            updated_by_role=actor_role,
            updated_by_id=actor_id,
            updated_by_name=actor_name,
            verification_status=effective_status,
            is_active=True
        )
        db.session.add(batch)
        db.session.flush()
        movement_type = 'Received'

    db.session.add(StockMovement(
        batch_id=batch.id,
        hospital_id=hospital_id,
        vaccine_id=vaccine_id,
        movement_type=movement_type,
        quantity_delta=delta,
        balance_after=batch.available_quantity,
        actor_role=actor_role,
        actor_id=actor_id,
        actor_name=actor_name,
        reference_type='inventory_batch',
        reference_id=batch.id,
        notes=notes or f'{movement_type} batch {batch.batch_number}'
    ))
    record_audit_log(
        f'inventory_batch_{movement_type.lower()}',
        'inventory_batch',
        batch.id,
        f'Hospital #{hospital_id}, Vaccine #{vaccine_id}, Batch {batch.batch_number}: available={batch.available_quantity} ({effective_status})',
        actor_role=actor_role,
        actor_id=actor_id
    )
    return batch


def reserve_dose_for_appointment(appointment, actor_role, actor_id, actor_name):
    """
    Atomically reserve 1 dose from the earliest-expiring verified, non-stale batch.
    Raises ValueError if insufficient verified stock exists.
    """
    if appointment.reserved_quantity and appointment.reserved_quantity > 0:
        return appointment.batch

    today = date.today()
    stale_days = _stale_days()
    candidates = InventoryBatch.query.filter(
        InventoryBatch.hospital_id == appointment.hospital_id,
        InventoryBatch.vaccine_id == appointment.vaccine_id,
        InventoryBatch.is_active.is_(True),
        InventoryBatch.verification_status == 'Verified',
        InventoryBatch.expiry_date >= today,
        InventoryBatch.available_quantity >= 1
    ).order_by(InventoryBatch.expiry_date.asc()).all()

    chosen = next((b for b in candidates if not b.is_stale(stale_days)), None)
    if not chosen:
        raise ValueError(
            'Insufficient verified, up-to-date vaccine stock at this hospital. '
            'Hospital staff must verify active batch inventory before confirming.'
        )

    chosen.available_quantity -= 1
    chosen.reserved_quantity += 1
    chosen.last_updated = datetime.utcnow()
    appointment.batch_id = chosen.id
    appointment.reserved_quantity = 1

    db.session.add(StockMovement(
        batch_id=chosen.id,
        hospital_id=appointment.hospital_id,
        vaccine_id=appointment.vaccine_id,
        movement_type='Reserved',
        quantity_delta=-1,
        balance_after=chosen.available_quantity,
        actor_role=actor_role,
        actor_id=actor_id,
        actor_name=actor_name,
        reference_type='appointment',
        reference_id=appointment.id,
        notes=f'Reserved 1 dose for Appointment #{appointment.id}'
    ))
    return chosen


def release_dose_for_appointment(appointment, actor_role, actor_id, actor_name, reason='Released'):
    """Release a previously reserved dose back to available stock (if not expired)."""
    if not appointment.reserved_quantity or appointment.reserved_quantity <= 0 or not appointment.batch_id:
        return None

    batch = db.session.get(InventoryBatch, appointment.batch_id)
    if not batch:
        appointment.reserved_quantity = 0
        return None

    qty = min(appointment.reserved_quantity, batch.reserved_quantity)
    if qty <= 0:
        appointment.reserved_quantity = 0
        return batch

    batch.reserved_quantity -= qty
    if not batch.is_expired:
        batch.available_quantity += qty
        movement_type = 'Released'
        delta = qty
    else:
        movement_type = 'Expired'
        delta = 0
    batch.last_updated = datetime.utcnow()
    appointment.reserved_quantity = 0

    db.session.add(StockMovement(
        batch_id=batch.id,
        hospital_id=appointment.hospital_id,
        vaccine_id=appointment.vaccine_id,
        movement_type=movement_type,
        quantity_delta=delta,
        balance_after=batch.available_quantity,
        actor_role=actor_role,
        actor_id=actor_id,
        actor_name=actor_name,
        reference_type='appointment',
        reference_id=appointment.id,
        notes=f'{reason} — Appointment #{appointment.id}'
    ))
    return batch


def administer_dose_for_appointment(appointment, doctor, given_date, doctor_notes=None):
    """
    Confirm clinical vaccine administration:
    - Marks Appointment Completed & VaccinationRecord Completed
    - Converts reserved stock into administered stock (or deducts verified available stock if unreserved)
    - Logs StockMovement('Administered') and AuditLog
    """
    if appointment.status == 'Completed':
        raise ValueError('Appointment has already been completed.')
    if appointment.status not in ('Confirmed', 'Requested'):
        raise ValueError(f'Cannot administer vaccine for appointment in status {appointment.status}.')

    batch = db.session.get(InventoryBatch, appointment.batch_id) if appointment.batch_id else None

    if appointment.reserved_quantity > 0 and batch:
        if batch.reserved_quantity < 1:
            raise ValueError('Reserved stock inconsistency detected on batch.')
        batch.reserved_quantity -= 1
        batch.administered_quantity += 1
        batch.last_updated = datetime.utcnow()
        delta = 0
    else:
        # Must still verify live available stock exists so stock never goes negative
        today = date.today()
        stale_days = _stale_days()
        candidates = InventoryBatch.query.filter(
            InventoryBatch.hospital_id == appointment.hospital_id,
            InventoryBatch.vaccine_id == appointment.vaccine_id,
            InventoryBatch.is_active.is_(True),
            InventoryBatch.verification_status == 'Verified',
            InventoryBatch.expiry_date >= today,
            InventoryBatch.available_quantity >= 1
        ).order_by(InventoryBatch.expiry_date.asc()).all()
        batch = next((b for b in candidates if not b.is_stale(stale_days)), None)
        if not batch:
            raise ValueError('No verified, non-expired stock available to administer this dose.')
        batch.available_quantity -= 1
        batch.administered_quantity += 1
        batch.last_updated = datetime.utcnow()
        appointment.batch_id = batch.id
        delta = -1

    appointment.reserved_quantity = 0
    appointment.status = 'Completed'
    appointment.doctor_id = doctor.id
    appointment.completed_at = datetime.utcnow()

    rec = db.session.get(VaccinationRecord, appointment.record_id)
    if rec:
        rec.status = 'Completed'
        rec.given_date = given_date
        rec.doctor_id = doctor.id
        rec.hospital_id = appointment.hospital_id
        rec.batch_number = batch.batch_number
        if doctor_notes:
            rec.doctor_notes = doctor_notes

    db.session.add(StockMovement(
        batch_id=batch.id,
        hospital_id=appointment.hospital_id,
        vaccine_id=appointment.vaccine_id,
        movement_type='Administered',
        quantity_delta=delta,
        balance_after=batch.available_quantity,
        actor_role='doctor',
        actor_id=doctor.id,
        actor_name=doctor.name,
        reference_type='appointment',
        reference_id=appointment.id,
        notes=f'Administered to child KB-{appointment.child_id:05d} (Batch {batch.batch_number})'
    ))
    record_audit_log(
        'appointment_vaccine_administered',
        'appointment',
        appointment.id,
        f'Dr. {doctor.name} administered {appointment.vaccine.name} (Batch {batch.batch_number}) for child KB-{appointment.child_id:05d}',
        actor_role='doctor',
        actor_id=doctor.id,
        actor_email=doctor.email
    )
    return batch
