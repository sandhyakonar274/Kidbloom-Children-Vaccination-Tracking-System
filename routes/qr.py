from flask import Blueprint, render_template
from flask_login import current_user
from models import QRCodeCard, VaccinationRecord, Parent, Doctor, Admin
from utils import sync_child_overdue_records, compute_child_immunization_score, record_audit_log

qr_bp = Blueprint('qr', __name__)


@qr_bp.route('/verify-card/<string:token>')
def verify_card(token):
    """
    Privacy-preserving QR verification endpoint.
    Unauthenticated scans show only non-PII authenticity & immunization compliance counts.
    Full child & vaccine details are shown only to the child's Parent, an active Doctor, or Admin.
    """
    qr_card = QRCodeCard.query.filter_by(card_hash=token).first()
    if not qr_card:
        return render_template('public/qr_verify.html', card_valid=False), 404

    child = qr_card.child
    sync_child_overdue_records(child.id)
    records = VaccinationRecord.query.filter_by(child_id=child.id).order_by(VaccinationRecord.due_date.asc()).all()

    completed_records = [r for r in records if r.status == 'Completed']
    upcoming_records = [r for r in records if r.status in ('Upcoming', 'Pending Approval')]
    missed_records = [r for r in records if r.status == 'Missed']
    score, score_label = compute_child_immunization_score(records)

    is_authorized = False
    if current_user.is_authenticated:
        if isinstance(current_user, Admin):
            is_authorized = True
        elif isinstance(current_user, Doctor) and current_user.is_active:
            is_authorized = True
        elif isinstance(current_user, Parent) and child.parent_id == current_user.id:
            is_authorized = True

    if is_authorized:
        record_audit_log(
            action='qr_card_verified_authorized',
            target_type='child',
            target_id=child.id,
            details=f'Authorized QR verification for KB-{child.id:05d}',
            commit=True
        )

    return render_template(
        'public/qr_verify.html',
        card_valid=True,
        qr_card=qr_card,
        is_authorized=is_authorized,
        card_code=f"KB-{child.id:05d}",
        child=child if is_authorized else None,
        records=records if is_authorized else [],
        completed_count=len(completed_records),
        upcoming_count=len(upcoming_records),
        missed_count=len(missed_records),
        total_count=len(records),
        score=score,
        score_label=score_label
    )
