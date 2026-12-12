# KidBloom — Avishkar University-Level Technical & Commercialisation Dossier

> **Integrity & Honesty Policy:** All pricing tiers (`₹499 / ₹999 / ₹1,999`) and unit-economics projections are proposed assumptions pending market validation. Live Razorpay payments, SMTP email OTP, and Fast2SMS delivery require valid external gateway credentials & business KYC in `.env`. No fake hospitals, demo user accounts, or fabricated stock are seeded.

---

## 1. Problem Statement & Real-World Gap
1. **Fragmented Paper Records:** Families lose physical Mother & Child Protection (MCP) cards during clinic switches or migration.
2. **Unconfirmed Vaccine Availability:** Parents do not know which verified nearby hospital currently holds non-expired stock for a specific UIP dose.
3. **Missed & Delayed Immunizations:** Overdue doses go untracked and clinics lack atomic slot + stock reservation workflows.
4. **Clinic Workflow & Financial Silos:** Standalone pediatric clinics cannot afford ₹10,000+/month enterprise hospital ERPs to manage batches, doctors, appointments, and digital immunization cards.

---

## 2. Proposed Solution & Innovation
**KidBloom** is a verified **B2B2C Vaccination Coordination & Institutional SaaS Platform**:
- **Verified Hospital Registry:** Multi-step institutional onboarding (license, address/PIN, coordinates, OTP verification, supporting docs) reviewed by platform administrators (`Verified`, `Pending Verification`, `Verification Expired`, `Rejected`). Only `Verified` hospitals appear in public search/booking.
- **Batch-Level Stock & Staleness Transparency:** Real `InventoryBatch` tracking (manufacturer, batch number, available, reserved, administered, expiry, last updated by whom) plus an immutable `StockMovement` ledger. Stale or unverified batches automatically display **"Availability not confirmed"**.
- **Atomic Appointment & Stock Reservation Workflow:** Hospital confirmation atomically reserves 1 dose from the earliest-expiring verified batch; cancellation releases it; doctor administration moves `reserved -> administered` and marks `VaccinationRecord` as `Completed`.
- **Genuine Razorpay Subscription Lifecycle:** Server-side order creation (`idempotency_key`), `HMAC-SHA256` checkout signature verification, idempotent `/webhooks/razorpay` processing (`WebhookEvent`), GST/receipt `Invoice` generation, automatic expiry enforcement, and audited exception-only admin grants (`Admin_Granted`, never falsely marked `Paid`).
- **Privacy-Preserving QR Verification:** QR codes encode only an opaque cryptographic token URL (`/verify-card/<token>`)—never raw PII. Public scanners see only authenticity and anonymized dose counts; full records require authorized Parent, Hospital-linked Doctor, or Admin login, and parents can rotate tokens to revoke lost cards.

---

## 3. System Architecture Diagram

```mermaid
flowchart TB
    subgraph Clients["Role Portals (Bootstrap 5 + Chart.js)"]
        P["Parent Portal (Free)"]
        H["Hospital Representative Portal"]
        D["Doctor Portal (Hospital-Linked)"]
        A["Admin Console (CLI-Provisioned)"]
    end

    subgraph App["Flask Application Core"]
        Auth["Auth & Rate Limiter + CSRF + OTP"]
        ParentBP["Parent Blueprint"]
        HospBP["Hospital Blueprint + /webhooks/razorpay"]
        DocBP["Doctor Blueprint"]
        AdminBP["Admin Blueprint + JSON/CSV Backup"]
        QRBP["Tokenized QR Verification"]
    end

    subgraph Services["Domain Services"]
        InvSvc["Inventory & Reservation Service"]
        PaySvc["Razorpay Payment & Subscription Service"]
        NotifSvc["SMTP Email + Fast2SMS Adapter"]
        PDFSvc["ReportLab PDF + QR PNG Generator"]
    end

    subgraph Storage["Relational DB (SQLite Dev / PostgreSQL Prod)"]
        DB[("18+ Relational Tables + Immutable AuditLog & StockMovement")]
    end

    Clients --> App
    App --> Services
    Services --> DB
    PaySvc <-->|"Orders API + HMAC Webhooks"| RZP["Razorpay Gateway (Sandbox/Live)"]
    NotifSvc <-->|"TLS SMTP / HTTPS"| ExtMsg["Email SMTP / Fast2SMS"]
```

---

## 4. Database Entity-Relationship Diagram

```mermaid
erDiagram
    ADMIN ||--o{ HOSPITAL : verifies
    HOSPITAL ||--o{ HOSPITAL_STAFF : employs
    HOSPITAL ||--o{ DOCTOR : links
    HOSPITAL ||--o{ INVENTORY_BATCH : stocks
    HOSPITAL ||--o{ HOSPITAL_SUBSCRIPTION : holds
    HOSPITAL ||--o{ PAYMENT_TRANSACTION : initiates
    HOSPITAL ||--o{ VERIFICATION_DOCUMENT : submits
    HOSPITAL ||--o{ HOSPITAL_ISSUE_REPORT : receives

    SUBSCRIPTION_PLAN ||--o{ HOSPITAL_SUBSCRIPTION : defines
    HOSPITAL_SUBSCRIPTION ||--o{ PAYMENT_TRANSACTION : billed_by
    PAYMENT_TRANSACTION ||--o| INVOICE : generates

    PARENT ||--o{ CHILD : manages
    CHILD ||--o{ VACCINATION_RECORD : has
    CHILD ||--o| QR_CODE_CARD : owns
    CHILD ||--o{ GROWTH_RECORD : logs
    VACCINE ||--o{ VACCINATION_RECORD : schedules
    VACCINE ||--o{ INVENTORY_BATCH : tracked_in

    INVENTORY_BATCH ||--o{ STOCK_MOVEMENT : records
    INVENTORY_BATCH ||--o{ APPOINTMENT : reserves_for
    VACCINATION_RECORD ||--o{ APPOINTMENT : booked_via
    DOCTOR ||--o{ APPOINTMENT : administers
```

---

## 5. End-to-End Vaccination & Stock Workflow

```mermaid
sequenceDiagram
    participant Parent
    participant App as KidBloom Server
    participant Hosp as Hospital Staff
    participant Doc as Hospital Doctor
    participant DB as Database (Atomic Tx)

    Parent->>App: Search Verified Hospitals & Check Batch Stock
    App-->>Parent: Verified stock + last_updated (or "Availability not confirmed")
    Parent->>App: Submit Appointment Request (Child + Due Vaccine)
    App->>DB: Create Appointment (status = Requested)
    Hosp->>App: Review & Confirm Appointment
    App->>DB: Check verified non-stale batch >= 1; available -= 1, reserved += 1
    App->>DB: Insert StockMovement (Reserved) & Appointment (Confirmed)
    App-->>Parent: Notification + SMS Confirmation
    Doc->>App: Administer Vaccine on Visit Date
    App->>DB: reserved -= 1, administered += 1; StockMovement (Administered)
    App->>DB: Appointment = Completed, VaccinationRecord = Completed, AuditLog
    App-->>Parent: Completion Notification + Updated QR/PDF Record
```

---

## 6. Hospital Onboarding & Batch Inventory Workflows

### Hospital Onboarding & Verification
1. Representative registers at `/hospital/register` with institutional address, city, PIN, contact phone, license number, supporting document (`PNG/JPG/PDF`), and OTP-verified email.
2. Hospital enters `Pending Verification` status (hidden from `/parent/hospitals` and `/parent/book-appointment`).
3. Admin reviews uploaded proof at `/admin/hospitals` and transitions status to `Verified`, `Verification Expired`, or `Rejected` (logged in `AuditLog`).
4. Users can flag inaccurate details via **Report Incorrect Info**; Admin resolves flagged items in `/admin/hospitals`.

### Batch Inventory & Staleness Control
1. Hospital staff or hospital-linked doctors record real `InventoryBatch` entries (`manufacturer`, `batch_number`, `available_quantity >= 0`, `expiry_date`, `received_date`).
2. Every addition, manual adjustment, reservation, release, or administration appends a `StockMovement` row.
3. Batches not updated within `STOCK_STALE_DAYS` (default `7` days) or marked `Unverified` automatically display **"Availability not confirmed"** and cannot be reserved for appointments until re-verified.

---

## 7. Razorpay Payment Gateway Setup & Production Checklist

### Sandbox Setup
1. Create a Razorpay Test account and generate `rzp_test_` Key ID and Key Secret.
2. Configure `.env`:
   - `RAZORPAY_MODE=SANDBOX`
   - `RAZORPAY_KEY_ID=rzp_test_...`
   - `RAZORPAY_KEY_SECRET=...`
   - `RAZORPAY_WEBHOOK_SECRET=...`
3. Configure Razorpay Dashboard webhook URL: `https://<domain>/webhooks/razorpay` for `payment.captured`, `order.paid`, and `payment.failed`.

### Production Activation Checklist
- Complete Razorpay business KYC & bank verification.
- Switch to `rzp_live_` keys and `RAZORPAY_MODE=LIVE`.
- Deploy behind HTTPS/TLS (`SESSION_COOKIE_SECURE=true`, `WTF_CSRF_ENABLED=true`).
- Migrate from SQLite to managed **PostgreSQL** (`DATABASE_URL=postgresql+psycopg2://...`) with automated daily encrypted backups.
- Configure live SMTP credentials (`SMTP_*`) and DLT-approved Fast2SMS credentials (`SMS_MODE=LIVE`).
- Provision initial admin exclusively via `flask --app app create-admin` (no default credentials in source code).
- Schedule `flask --app app check-expirations` via daily cron/Task Scheduler to expire lapsed subscriptions and queue renewal reminders.
- Conduct formal legal review against India's **DPDP Act, 2023** before onboarding live patient cohorts.

---

## 8. Business Model, Commercialisation & Financial Feasibility (Illustrative)
- **Parent Access:** **Free** (drives family adoption and QR/schedule pull).
- **Proposed Institutional Tiers (Subject to Pilot Validation):**
  - **Basic (₹499/month*):** Verified listing, digital records, 1 linked doctor, basic batch stock.
  - **Standard (₹999/month*):** Up to 5 doctors, QR records, appointment stock reservations, reminders, growth charts.
  - **Premium (₹1,999/month*):** Up to 25 doctors/staff, full stock ledger & audit reports, priority onboarding.
- **Additional Channels:** NGO/CSR sponsored clinic access (`Admin_Granted` with mandatory audited justification), onboarding/training workshops, custom institutional deployments.
- **Commercialisation Phases:** Phase 1 Prototype & Security Validation → Phase 2 Controlled Clinic Pilots (no fake partnerships claimed) → Phase 3 Paid Institutional Subscriptions → Phase 4 NGO/CSR Rural Expansion.

---

## 9. Security & Privacy Architecture
- Salted password hashing (`Werkzeug` scrypt/PBKDF2); no plain passwords or card/UPI/banking credentials stored.
- Strict role-based isolation (`Parent`, `HospitalStaff`, `Doctor`, `Admin`) + cross-hospital isolation (`hospital_id` checks on batches, appointments, doctors, invoices).
- Session-bound CSRF tokens, `HttpOnly`/`SameSite=Lax` cookies, security headers, sliding-window rate limiting (`429`) on login/OTP/reset endpoints.
- Opaque zero-PII QR verification (`/verify-card/<token>`) with parent token rotation.
- Immutable `AuditLog` and `StockMovement` ledgers; sanitized JSON backup export (`/admin/backup/download`).
