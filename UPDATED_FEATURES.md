# KidBloom Updated Build

This build preserves the existing Flask/MySQL/SQLite application and adds the requested healthcare workflows.

## Added / rebuilt
- Secure vaccination rescheduling: today through exactly 3 calendar months, with frontend and backend validation.
- Doctor reschedule approval/rejection with correct vaccination-date/status updates and parent notifications.
- Dynamic ReportLab vaccination PDF containing the selected child's database information and actual QR image.
- Growth dashboard using real `GrowthRecord` data with separate height and weight charts, summary cards, chronological history, and empty/single-record handling.
- Rebuilt Doctor Dashboard with database-backed statistics.
- Doctor vaccination approval/rejection workflow.
- Dedicated Doctor reschedule request management.
- Doctor child search and child records view.
- Personalized mother/parent diet plans stored in `mother_diet_plans`.
- Doctor-provided medical/medication recommendations stored in `medical_recommendations`.
- Parent-only recommendation display with account/child isolation.
- Responsive healthcare UI enhancements, cards, badges, hover effects, animations, charts, and mobile styling.

## New database tables
The application uses `db.create_all()` and will create these new tables on startup if they do not exist:
- `mother_diet_plans`
- `medical_recommendations`

Existing tables and relationships are preserved.

## Install dependencies
From the `kidbloom/kidbloom` directory:

```powershell
& "C:/Program Files/Python313/python.exe" -m pip install -r requirements.txt
```

## Run

```powershell
& "C:/Program Files/Python313/python.exe" "c:/path/to/kidbloom/kidbloom/app.py"
```

The application keeps the existing MySQL-first / SQLite-fallback behavior.


## October 2026 update
- Added a dedicated Mother Portal with interactive pregnancy milestones and trimester/post-natal nutrition guidance.
- Repaired OTP dispatch flow with Indian mobile number normalization, session verification, and live Fast2SMS configuration.
- Added SMS delivery logs and routed doctor-triggered system notifications through the configured SMS service.
- Parent dashboard marks overdue upcoming vaccinations as Missed; doctor verification marks administered doses as Completed.
- Updated Doctor Portal navigation and recommendation forms, including date validation and removal of requested fields.
- See `SMS_SETUP.md` for required environment variables and provider caveats.
