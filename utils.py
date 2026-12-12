import os
import secrets
import html
import qrcode
from datetime import datetime, date, timedelta
from flask import request, has_request_context
from flask_login import current_user
from models import (
    db, Vaccine, VaccinationRecord, QRCodeCard, HospitalInventory,
    GrowthRecord, AuditLog
)
from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image, HRFlowable
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle


ALLOWED_IMAGE_EXTENSIONS = {'png', 'jpg', 'jpeg', 'webp'}


def allowed_image_file(filename):
    """Return True if filename has a safe, allowed image extension."""
    if not filename or '.' not in filename:
        return False
    ext = filename.rsplit('.', 1)[-1].lower()
    return ext in ALLOWED_IMAGE_EXTENSIONS


def record_audit_log(action, target_type=None, target_id=None, details=None,
                     actor_role=None, actor_id=None, actor_email=None, commit=False):
    """Record an immutable audit entry for sensitive platform or clinical operations."""
    try:
        if actor_role is None and has_request_context() and current_user.is_authenticated:
            actor_role = current_user.__class__.__name__.lower()
            actor_id = getattr(current_user, 'id', None)
            actor_email = getattr(current_user, 'email', None)
        ip_addr = request.remote_addr if has_request_context() else None
        entry = AuditLog(
            actor_role=actor_role or 'system',
            actor_id=actor_id,
            actor_email=actor_email,
            action=action[:80],
            target_type=target_type[:60] if target_type else None,
            target_id=target_id,
            details=details,
            ip_address=ip_addr
        )
        db.session.add(entry)
        if commit:
            db.session.commit()
    except Exception:
        # Audit logging must not mask an active rollback; caller decides transaction boundary.
        pass


def sync_overdue_records(child_id=None):
    """Transition overdue 'Upcoming' vaccination records to 'Missed' (all children or one child)."""
    today = date.today()
    query = VaccinationRecord.query.filter(
        VaccinationRecord.status == 'Upcoming',
        VaccinationRecord.due_date < today
    )
    if child_id is not None:
        query = query.filter(VaccinationRecord.child_id == child_id)
    overdue = query.all()
    if overdue:
        for rec in overdue:
            rec.status = 'Missed'
        db.session.commit()
    return len(overdue)


def sync_child_overdue_records(child_id):
    """Transition overdue 'Upcoming' vaccination records for a child to 'Missed'."""
    return sync_overdue_records(child_id=child_id)


def compute_child_immunization_score(records):
    """Compute a real immunization compliance score (0-100) and status label from records."""
    today = date.today()
    due_or_done = [
        r for r in records
        if r.status in ('Completed', 'Missed', 'Pending Approval') or r.due_date <= today
    ]
    completed_count = sum(1 for r in records if r.status == 'Completed')
    missed_count = sum(1 for r in records if r.status == 'Missed')

    if not due_or_done:
        return 100, "On Track (Upcoming)"

    score = int(round((completed_count / len(due_or_done)) * 100))
    score = max(0, min(100, score))

    if missed_count == 0 and score >= 90:
        label = "Excellent Immunization"
    elif score >= 75:
        label = "Good — Keep Tracking"
    elif score >= 50:
        label = "Follow-up Recommended"
    else:
        label = "Catch-up Required"
    return score, label


def generate_vaccination_schedule(child):
    """
    Automatically populates vaccination_records for a child based on DOB and default Vaccines list.
    """
    vaccines = Vaccine.query.order_by(Vaccine.age_days.asc()).all()
    if not vaccines:
        return

    today = datetime.now().date()
    for vaccine in vaccines:
        due_date = child.dob + timedelta(days=vaccine.age_days)
        status = 'Missed' if due_date < today else 'Upcoming'

        record = VaccinationRecord(
            child_id=child.id,
            vaccine_id=vaccine.id,
            due_date=due_date,
            status=status
        )
        db.session.add(record)
    db.session.commit()


def _resolve_qr_base_url(base_url=None):
    if base_url:
        return str(base_url).rstrip('/')
    if has_request_context():
        return request.host_url.rstrip('/')
    return 'http://127.0.0.1:5000'


def generate_qr_card(child, qr_folder_path, base_url=None, force_rotate=False):
    """
    Generate a privacy-preserving QR code image for a child.
    The QR payload encodes ONLY an opaque verification URL (/verify-card/<token>)
    and never embeds raw PII or medical details.
    """
    os.makedirs(qr_folder_path, exist_ok=True)
    qr_card = QRCodeCard.query.filter_by(child_id=child.id).first()

    # Rotate legacy non-opaque tokens (KB-QR-...) or when explicitly requested
    existing_token = qr_card.card_hash if qr_card else None
    is_legacy = bool(existing_token and existing_token.startswith('KB-QR-'))
    if force_rotate or not existing_token or is_legacy:
        token = secrets.token_urlsafe(24)
    else:
        token = existing_token

    filename = f"qr_child_{child.id}.png"
    filepath = os.path.join(qr_folder_path, filename)
    verify_url = f"{_resolve_qr_base_url(base_url)}/verify-card/{token}"

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=4,
    )
    qr.add_data(verify_url)
    qr.make(fit=True)

    img = qr.make_image(fill_color="#17324D", back_color="#FFFFFF")
    img.save(filepath)

    rel_path = f"qr_codes/{filename}"

    if not qr_card:
        qr_card = QRCodeCard(
            child_id=child.id,
            qr_code_path=rel_path,
            card_hash=token
        )
        db.session.add(qr_card)
    else:
        qr_card.qr_code_path = rel_path
        qr_card.card_hash = token
    db.session.commit()
    return rel_path


def generate_pdf_vaccination_report(child, pdf_folder_path):
    """Generate a dynamic PDF report for exactly the supplied child."""
    os.makedirs(pdf_folder_path, exist_ok=True)
    sync_child_overdue_records(child.id)

    qr_dir = os.path.join(os.path.dirname(pdf_folder_path), 'qr_codes')
    if not child.qr_card or (child.qr_card.card_hash or '').startswith('KB-QR-'):
        generate_qr_card(child, qr_dir)

    filename = f"vaccination_report_child_{child.id}.pdf"
    filepath = os.path.join(pdf_folder_path, filename)
    records = VaccinationRecord.query.filter_by(child_id=child.id).order_by(VaccinationRecord.due_date.asc()).all()
    growth_latest = GrowthRecord.query.filter_by(child_id=child.id).order_by(GrowthRecord.record_date.desc(), GrowthRecord.id.desc()).first()

    completed = [r for r in records if r.status == 'Completed']
    upcoming = [r for r in records if r.status in ('Upcoming', 'Pending Approval') and r.due_date >= datetime.now().date()]
    next_vaccine = upcoming[0] if upcoming else None
    score, score_label = compute_child_immunization_score(records)

    doc = SimpleDocTemplate(filepath, pagesize=letter, rightMargin=32, leftMargin=32, topMargin=32, bottomMargin=34)
    styles = getSampleStyleSheet()
    title = ParagraphStyle('KBTitle', parent=styles['Heading1'], fontName='Helvetica-Bold', fontSize=20, leading=24, textColor=colors.HexColor('#0b5ed7'), alignment=1, spaceAfter=4)
    sub = ParagraphStyle('KBSub', parent=styles['Normal'], fontSize=9, leading=12, textColor=colors.HexColor('#5f6b7a'), alignment=1, spaceAfter=10)
    h2 = ParagraphStyle('KBH2', parent=styles['Heading2'], fontName='Helvetica-Bold', fontSize=12, leading=15, textColor=colors.HexColor('#17324d'), spaceBefore=10, spaceAfter=7)
    body = ParagraphStyle('KBBody', parent=styles['Normal'], fontSize=8.5, leading=11, textColor=colors.HexColor('#243447'))
    small = ParagraphStyle('KBSmall', parent=body, fontSize=7.5, leading=9.5)

    def esc(v):
        return html.escape(str(v if v is not None else '-'))

    qr_abs = None
    if child.qr_card and child.qr_card.qr_code_path:
        candidate = child.qr_card.qr_code_path.replace('\\', '/')
        if candidate.startswith('qr_codes/'):
            qr_abs = os.path.join(qr_dir, os.path.basename(candidate))
        else:
            qr_abs = os.path.join(os.path.dirname(pdf_folder_path), candidate)
        if not os.path.exists(qr_abs):
            qr_abs = None

    story = [
        Paragraph('KIDBLOOM', title),
        Paragraph('Child Vaccination & Growth Healthcare Report', sub),
        HRFlowable(width='100%', thickness=1.5, color=colors.HexColor('#20c997'), spaceAfter=10)
    ]

    info = [
        [Paragraph('<b>Child Name</b>', body), Paragraph(esc(child.name), body), Paragraph('<b>Child ID / UIP ID</b>', body), Paragraph(f'KB-{child.id:05d}', body)],
        [Paragraph('<b>Date of Birth</b>', body), Paragraph(child.dob.strftime('%d %B %Y'), body), Paragraph('<b>Age</b>', body), Paragraph(esc(child.age_display), body)],
        [Paragraph('<b>Gender</b>', body), Paragraph(esc(child.gender), body), Paragraph('<b>Blood Group</b>', body), Paragraph(esc(child.blood_group), body)],
        [Paragraph('<b>Parent / Guardian</b>', body), Paragraph(esc(child.parent.name), body), Paragraph('<b>Contact</b>', body), Paragraph(esc(child.parent.phone), body)],
        [Paragraph('<b>Birth Hospital</b>', body), Paragraph(esc(child.birth_hospital), body), Paragraph('<b>Location</b>', body), Paragraph(esc(f'{child.parent.village}, {child.parent.district}, {child.parent.state} - {child.parent.pincode}'), body)],
    ]
    if growth_latest:
        info.append([
            Paragraph('<b>Latest Weight</b>', body),
            Paragraph(f'{growth_latest.weight_kg} kg ({growth_latest.record_date.strftime("%d %b %Y")})', body),
            Paragraph('<b>Latest Height</b>', body),
            Paragraph(f'{growth_latest.height_cm} cm' + (f' | HC: {growth_latest.head_circ_cm} cm' if growth_latest.head_circ_cm else ''), body)
        ])

    info_table = Table(info, colWidths=[82, 178, 92, 160])
    info_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f5f9ff')),
        ('BOX', (0, 0), (-1, -1), 0.8, colors.HexColor('#dbe7f3')),
        ('INNERGRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#e8eef5')),
        ('PADDING', (0, 0), (-1, -1), 5),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE')
    ]))

    qr_flow = Image(qr_abs, width=96, height=96) if qr_abs else Paragraph('QR code unavailable', body)
    summary = [[info_table, qr_flow]]
    summary_table = Table(summary, colWidths=[420, 100])
    summary_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 8),
        ('TOPPADDING', (0, 0), (-1, -1), 0),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 0)
    ]))
    story.append(summary_table)

    story.append(Paragraph('Vaccination Summary', h2))
    summary_data = [
        [Paragraph('<b>Total</b>', body), Paragraph('<b>Completed</b>', body), Paragraph('<b>Upcoming</b>', body), Paragraph('<b>Missed</b>', body), Paragraph('<b>Compliance</b>', body)],
        [str(len(records)), str(len(completed)), str(sum(1 for r in records if r.status in ('Upcoming', 'Pending Approval'))), str(sum(1 for r in records if r.status == 'Missed')), f'{score}%']
    ]
    st = Table(summary_data, colWidths=[108] * 5)
    st.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0b5ed7')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('BOX', (0, 0), (-1, -1), 0.5, colors.HexColor('#d7e2ef')),
        ('INNERGRID', (0, 0), (-1, -1), 0.3, colors.HexColor('#e5edf5')),
        ('PADDING', (0, 0), (-1, -1), 6)
    ]))
    story.append(st)
    if next_vaccine:
        story.append(Spacer(1, 6))
        story.append(Paragraph(f"<b>Next vaccination:</b> {esc(next_vaccine.vaccine.name)} — {next_vaccine.due_date.strftime('%d %b %Y')} ({esc(next_vaccine.status)}) | <b>Status:</b> {esc(score_label)}", body))

    story.append(Paragraph('Vaccination History & Schedule', h2))
    data = [[
        Paragraph('<b>Vaccine</b>', small),
        Paragraph('<b>Dose</b>', small),
        Paragraph('<b>Age Group</b>', small),
        Paragraph('<b>Scheduled</b>', small),
        Paragraph('<b>Given</b>', small),
        Paragraph('<b>Status</b>', small),
        Paragraph('<b>Verified By</b>', small)
    ]]
    for r in records:
        doc_label = f"Dr. {r.doctor.name}" if r.doctor else '-'
        data.append([
            Paragraph(esc(r.vaccine.name), small),
            Paragraph(esc(r.vaccine.dose), small),
            Paragraph(esc(r.vaccine.age_group), small),
            Paragraph(r.due_date.strftime('%d-%b-%Y'), small),
            Paragraph(r.given_date.strftime('%d-%b-%Y') if r.given_date else '-', small),
            Paragraph(esc(r.status), small),
            Paragraph(esc(doc_label), small)
        ])
    vt = Table(data, colWidths=[92, 54, 72, 68, 68, 70, 86], repeatRows=1)
    vt.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#20c997')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#dbe4ec')),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fbfd')]),
        ('PADDING', (0, 0), (-1, -1), 4),
        ('VALIGN', (0, 0), (-1, -1), 'TOP')
    ]))
    story.append(vt)
    story.append(Spacer(1, 10))
    story.append(Paragraph(f"<b>Report generated:</b> {datetime.now().strftime('%d %B %Y, %I:%M %p')}", small))
    story.append(Spacer(1, 6))
    story.append(Paragraph('This report is generated from the child record currently associated with the logged-in parent account. The embedded QR code resolves only to a secure verification token; full medical details require authorized login. Please consult an authorized healthcare professional for medical decisions.', small))

    def footer(canvas, doc_obj):
        canvas.saveState()
        canvas.setFont('Helvetica', 7)
        canvas.setFillColor(colors.HexColor('#6c757d'))
        canvas.drawString(32, 18, 'KidBloom Healthcare System — Digital Immunization Record')
        canvas.drawRightString(580, 18, f'Page {doc_obj.page}')
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return f'pdf_reports/{filename}'
