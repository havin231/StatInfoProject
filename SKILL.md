# AGENT SKILL: StatInfoPRO LMS Specialist

> [!IMPORTANT]
> **MAINTENANCE RULES:**
> 1. This `SKILL.md` file MUST be updated after EVERY change to the codebase to maintain an accurate source of truth for the agent.
> 2. Whenever a change or new feature is added, **VersionDetails.txt** MUST be updated with the details, changes, and improvements.
> 3. Whenever a change or new feature is added, a new versioned snapshot folder (e.g. `version_0.4.2`) MUST be created inside `/home/havin/Documents/statinfopro/` copying all current project files.
> 4. Ensure the File Organization (Git, PythonAnywhere, Local) inside this file remains up to date.


## 1. PROJECT IDENTITY & CONTEXT
- **System Name:** StatInfoProject (StatInfoPRO)
- **Current Version:** 1.0.0 (2026-12-13)
- **Deployment:** PythonAnywhere (Linux/Bash/MySQL).
- **Primary Language:** Python 3.10 / Flask 3.0.0.
- **Frontend:** HTML5, Bootstrap 5.3, Jinja2, Custom CSS Variables.
- **Context:** A bilingual (English/Kurdish) Learning Management System for the University of Sulaimani.

## RECENT CHANGES (v1.0.0 — First Official Launch)
- **Portal Bookmarks, Per-Email Queue Control, Student Soft-Delete, Global Password Toggle & Selective CSV Import (`e884fb6a23fc_v100_subject_bookmarks_rule_delivery_.py`, 43 SQLAlchemy Models, 40 CSVs)**:
  - **Official Launch Polish & Home Completed `%` (`index.html`, `public.py`)**: Removed the `"this website is still under construction."` banner on `/`, switched Home subject card progress bars for signed-in Portal Students & Guests to `Completed Lectures` `%`, and added top-right AJAX Subject Bookmark buttons (`homeSubjBmBtn_<id>`, supporting manual bookmarking, teacher-locked protection, and unbookmark confirmation).
  - **Subject Bookmarks, Auto-Bookmarking & Split Paginated Portal (`SubjectBookmark`, `portal.py`, `portal/dashboard.html`, `teacher.py`, `teacher/students.html`, `edit_student.html`, `student_import_preview.html`)**: Bookmarking any lecture inside a subject auto-bookmarks the parent Subject; Staff choose per-student **Auto-Bookmark & Lock Subjects** checkboxes (`locked_subject_ids`, defaulting to all taught subjects checked) on Student create/attach/edit/bulk import; `/my-account` displays only bookmarked subjects split cleanly into **`Assigned Subjects (Teacher Locked)`** (`#lockedSubjectsCard`) vs **`Bookmarked Subjects`** (`#optionalSubjectsCard`, unbookmarkable w/ confirmation) with uncapped storage and 4-item-per-page JS pagination.
  - **Soft-Delete Student -> Guest & Admin-Only Guest Deletion (`teacher.py`, `portal.py`, `admin/guests.html`)**: Removing a student from a teacher roster converts them to a Guest (`is_student=False`, preserving their 8-character code and exam/lecture history and unlocking teacher-locked `SubjectBookmark`s); only Admins can permanently purge Guest accounts via `POST /admin/guests/<id>/delete`.
  - **Global Password Hide/Unhide Eye Toggle (`base.html`)**: Added site-wide RTL-aware `enhancePasswordInputs()` script attaching accessible eye visibility toggles to every `input[type="password"]` input including modals and dynamic forms.
  - **Per-Specific-Email & Per-Rule Queue Delivery Control (`email_service.py`, `automation_engine.py`, `admin.py`, `admin/emails.html`)**: Upgraded `?tab=queue` from coarse categories to granular `Async Queue` vs `Send Immediately` toggles across **all 23 system email templates** (`EMAIL_TEMPLATE_QUEUE_META`, with Smart Defaults and time-sensitive amber warnings) plus per-rule `AutomationRule.delivery_mode` (`queue` | `immediate`) in `?tab=queue`, Create Rule Step 2, and Edit Rule modal.
  - **40-CSV Backup/Restore & Admin-Only Selective CSV Import Center (`app/selective_import.py`, `admin/selective_import.html`, `selective_export.py`, `analytics.py`, `restore_center.html`)**: Expanded full backup/wipe/inspect/restore and selective export/import to **40 CSVs** (`40_subject_bookmarks.csv` + `AutomationRule.Delivery_Mode`); built `/admin/import/selective` supporting `.csv`/`.xlsx` across all 40 tables with Swap-Only enforcement on single-row config tables (`email_settings`, `siteinfo`, `email_templates`), Add / Swap Matching (w/ `Old -> New` diff) / Full Table Swap modes, mandatory interactive preview & inline spreadsheet editor, blank template CSVs, plain-text `users` password hashing & missing `students` code generation helpers, and automatic full **40-CSV pre-import backup ZIP saved & emailed (`emergency=True`) to the Admin** before atomic commit.
  - **Kurdish Localization & Full Verification (`app/translations/ku/`, `tests/test_v100_features.py`)**: Translated 100% of Sorani Kurdish entries (2024 strings, 0 empty, 0 fuzzy, compiled `messages.mo`) and added `tests/test_v100_features.py` (**114/114** full pytest suite passing).

## RECENT CHANGES (v0.9.15)
- **Scale Reliability, Queue Governance, Emergency Backups, Selective Export & Learning Polish (`5d2d99b1797a_v0915_queue_controls_ku_teacher_apply.py`, 42 SQLAlchemy Models, 39 CSVs)**:
  - **Per-Real-Client-IP Rate Limiting (`10 per 15 minutes`, POST-only) (`app/__init__.py`, `app/routes/auth.py`, `public.py`, `portal.py`)**: Added `ProxyFix(x_for=1, x_proto=1, x_host=1, x_prefix=1)` + `get_real_client_ip()` so proxy deployments isolate individual client IPs instead of locking out unrelated users; switched rate-limited endpoints (`login`, `forgot_password`, `reset_password`, `teacher_apply`, `setup`, `send_email_otp_api`, `submit_error_feedback`, `feedback_page`, `portal_access`) to `methods=["POST"]` and `"10 per 15 minutes"`, leaving `GET` page reloads unlimited.
  - **Email Queue Control Center & In-App Auto-Drain (`EmailSettings.queue_auto_process`, `queue_policy_json`, `app/email_service.py`, `admin.py`, `admin/emails.html`)**: Added dedicated `?tab=queue` control panel and `POST /admin/emails/queue/policy` allowing Admins to toggle automatic background queue processing vs. manual-only holding, configure per-email-type routing (`Async Queue` vs. `Send Immediately`) for `portal_notifications`, `admin_mirrors`, `daily_digests`, `automation_rules`, `bulk_welcome`, and `essential_fallback`, plus throttled `@app.after_request` schedulers (queue drain ~30s, auto-backup check ~5m).
  - **Emergency Auto-Backup Delivery Mode (`EmailSettings.backup_emergency_mode`, `email_service.py`, `analytics.py`, `restore_center.html`)**: Added `emergency=True` dispatch path for scheduled emergency backups bypassing Quota Guard, adaptive interval stretching, sender cooldowns, and daily sender limits (with non-attachment fallback if attachment delivery fails), preserved in `24_email_settings.csv`.
  - **Admin-Only, Mobile-Only Bottom Logout (`admin_dashboard.html`)**: Added `#adminMobileLogoutWrap` / `#adminMobileLogoutBtn` (`d-md-none`) rendered exclusively inside `admin_dashboard.html` for signed-in Admins on phones.
  - **Teacher Application Kurdish Bio & Purpose (`User.bio_ku`, `TeacherRequest.bio_ku`, `TeacherRequest.reason_ku`, `forms.py`, `teacher_apply.html`, `admin/teacher_requests.html`, `teacher_profile.html`)**: Added optional Kurdish Bio & Kurdish Purpose fields on `/teacher/apply`, displayed them in `/admin/teacher-requests`, copied `bio_ku` onto approved `User` accounts (`display_bio` & profile editing), and updated `1_users.csv` & `14_teacher_requests.csv`.
  - **Admin-Only Selective CSV Export Center (`app/selective_export.py`, `app/routes/analytics.py`, `app/templates/admin/selective_export.html`)**: Added `/admin/export/selective`, `/preview`, and `/download` supporting all 39 tables with table pickers, keyword/date/typed-predicate filters, unlimited custom column rules (AND/OR), column subsets, custom sorting/limit, live 10-row previews, single-CSV (`UTF-8-SIG` single BOM) or multi-table ZIP downloads, and `selective_csv_exported` audit logs.
  - **Editable Hidden Exam Shuffle Settings & One-Time-Only Enforcement (`content.py`, `private_builder.html`, `public.py`, `exam_gate.html`)**: Added shuffle & random subset controls to Hidden Exam creation, moved settings editing into an unclipped Bootstrap modal `#editPrivExamModal<id>`, and enforced single-attempt Hidden Exams for enrolled students (subsequent GETs show completion summary + Mistake Review link; repeat POSTs redirect cleanly).
  - **Home Bookmark `%` Bar & Subject Page Direct Bookmarks (`public.py`, `index.html`, `subject.html`)**: Added `Bookmarked Lectures` `%` progress bar to subject cards on `/` for signed-in portal accounts and direct AJAX Bookmark toggle buttons (`subj-bookmark-btn`) beside each lecture on `/subject/<slug>`.
  - **Staff Exam Preview Mode (Never Counted) (`public.py`, `exam.html`, `exam_review.html`)**: Logged-in Teachers & Admins previewing Public Exams, Lecture Quizzes, or Hidden Exams get live in-memory Mistake Review scoring (`Staff Preview Mode`) with zero `ExamResult`, `ExamAttemptAnswer`, `WeakTopicMastery`, or automation writes.
  - **All Email Placeholders Guide (`automation_engine.py`, `admin/emails.html`)**: Added `build_placeholder_catalog()` and interactive `#allPlaceholdersRefBox` in IF-THEN Step 3 listing every placeholder with descriptions, live sample email values, `Can Use` (`Insert`) vs `Cannot Use` badges, and trigger-specific unavailability explanations.
  - **Kurdish Localization & Full Verification (`app/translations/ku/`, `tests/test_v0915_features.py`)**: Translated all 118 new/fuzzy Sorani Kurdish entries (0 missing, 0 fuzzy, compiled `messages.mo`) and added `tests/test_v0915_features.py` (**108/108 tests passing**).

## RECENT CHANGES (v0.9.14)
- **Phase 4 — Scale, Async Queues & Automation Testing (`5078d2ca29ef_phase4_v0914_email_queue.py`, 42 SQLAlchemy Models, 39 CSVs)**:
  - **#12 Asynchronous Email Queue (Background Worker) (`EmailQueueJob`, `app/email_service.py`, `run_email_worker.py`, `app/routes/analytics.py`, `app/routes/admin.py`, `app/routes/helpers.py`, `admin/emails.html`)**: Added persistent DB job queue (`email_queue_job`), `enqueue_email()` / `enqueue_templated_email()` (delivering inline during normal tests unless `EMAIL_QUEUE_DEFER=True`), `process_email_queue()` with exponential backoff (`2m -> 10m -> 30m -> dead_letter`), and standalone CLI worker `run_email_worker.py` (single batch pass or `--loop --interval SEC`). Queued non-blocking portal notifications, admin notification mirrors, daily digests, automation dispatches, and bulk student welcomes while keeping OTPs & password resets synchronous with a `+2m` fallback retry job on transient failure. Added token-protected `/cron/process-email-queue`, Admin Queue Status Strip (`Pending`/`Retrying`/`Dead Letter`/`Sent` filters + `Process Now` & `Retry Failed` buttons with audit logs) inside `Delivery Logs` tab, live queue & dead-letter alerts in `/admin/health`, and expanded full backup/wipe/inspect/restore to **39 CSVs** (`39_email_queue_jobs.csv`).
  - **#13 Visual Automation Rule Tester ("Dry-Run") (`app/automation_engine.py`, `app/routes/admin.py`, `app/templates/admin/emails.html`)**: Upgraded "Dry-Run Test" into interactive modal `#ruleTesterModal` with dynamically generated editable payload fields pre-filled from `sample_payload`, displaying `WOULD FIRE` / `WOULD NOT FIRE`, Cooldown/Critical badges, condition-by-condition PASS/FAIL breakdown, resolved recipient list (with mute indicators), and side-by-side EN/KU previews without touching real notifications or `trigger_count`. Added **Test This Rule** inside Step 3 of the Create Builder (`POST /admin/emails/rules/simulate-draft`) and **Send Preview to My Email** (`POST /admin/emails/rules/send-test-email`) dispatching exclusively to `current_user.email` with zero side effects.
  - **Kurdish Localization & Verification (`app/translations/ku/`, `tests/test_v0914_phase4.py`)**: Translated all 43 new/fuzzy Sorani Kurdish entries (0 missing, 0 fuzzy, compiled `messages.mo`) and added `tests/test_v0914_phase4.py` (**97/97 tests passing**).

## RECENT CHANGES (v0.9.13)
- **Phase 3 — Teacher Productivity & Deep Analytics (Zero DB Migration Required, 41 Models, 38 CSVs)**:
  - **#5 Question Difficulty & Distractor Analytics (`app/routes/analytics.py`, `app/templates/analytics/_stats_macros.html`, `teacher/stats.html`, `admin/stats.html`)**: Added `_compute_question_insights()` aggregating `ExamAttemptAnswer` across public exams, lecture quizzes, and private exams; computes Attempts, `% Correct`, Difficulty (`Easy` >=70%, `Medium` 40–69%, `Hard` <40%, shown immediately from 1+ attempt), A/B/C/D option selection breakdown highlighting Top Distractor (`Top Wrong`), and Question Insights tab filters (`q_subject_id`, `q_page_id`, `q_private_exam_id`) plus Admin-only UTF-8-SIG export `GET /admin/stats/questions/export`.
  - **#14 Cohort & Score-Trend Analytics Charts (`app/routes/analytics.py`, `app/templates/analytics/_stats_macros.html`)**: Added `_compute_trend_and_cohort_charts()` supporting `Daily (30d)` | `Weekly (12w)` | `Monthly (12m)` | `All Time` toggle with Average Score & Pass Rate trend, Activity Volume, 4-bin Score Distribution Histogram (`0–49%`, `50–69%`, `70–89%`, `90–100%`), Department Cohort comparison, and Admin-only Teacher Roster Cohort comparison, with CSS-variable dark-mode auto-retheming and RTL Chart.js labels.
  - **#6 Side-by-Side EN/KU Translation Editor (`app/static/js/bilingual_editor.js`, `components.css`, `teacher/builder.html`, `admin/edit_about.html`, `teacher/dashboard.html`, `admin_dashboard.html`, `subject.html`)**: Added desktop Tabbed/Side-by-Side layout toggles (<992px auto-tabbed), proportional TinyMCE `Sync Scroll`, **Copy EN → KU** / **Copy KU → EN** helpers (with overwrite confirm), Question Bank Side-by-Side EN/KU view + **Needs Translation** filter, `_compute_missing_ku_subject_ids()`, and **Missing KU** badges across dashboards & lectures.
  - **#7 Bulk Student Import via CSV/Excel & Printable Login Slips (`app/routes/teacher.py`, `teacher/students.html`, `student_import_preview.html`, `student_login_slips.html`)**: Added memory-only `.csv`/`.xlsx` parsing (`GET /staff/students/import/template`, `POST /staff/students/import/preview`, `POST /staff/students/import/confirm`), duplicate/error validation, automatic Guest promotion (preserving 8-char code & exam history) and existing Student linking, optional welcome emails (unchecked by default when >50 rows), `students_bulk_imported` audit log, cuttable A4 Printable Login Slips (`/staff/students/import/slips/<token>`), and CSV code download (`/csv`).
  - **Kurdish Localization & Verification (`app/translations/ku/`, `tests/test_v0913_phase3.py`)**: Translated all new Sorani Kurdish strings (0 missing, 0 fuzzy, compiled `messages.mo`) and added `tests/test_v0913_phase3.py` (**93/93 tests passing**).

## RECENT CHANGES (v0.9.12)
- **Phase 2 — Assessment & Learning Loop (`6c9ff44420fd_phase2_v0912_learning_loop.py`, 41 SQLAlchemy Models, 38 CSVs)**:
  - **#4 Question Bank Randomization & Option Shuffling (`app/models.py`, `app/routes/content.py`, `app/routes/public.py`, `teacher/builder.html`, `teacher/private_builder.html`, `exam.html`)**: Added per-Subject (`exam_shuffle_questions`, `exam_shuffle_options`, `exam_question_limit`), per-Page (`quiz_shuffle_questions`, `quiz_shuffle_options`, `quiz_question_limit`), and per-PrivateExam (`shuffle_questions`, `shuffle_options`, `question_limit`) randomization settings; per-question `lock_options` checkbox; session-seeded per-attempt subset/option-order persistence across refreshes (`exam_attempt_state`); teacher warning banner when `N > total` while gracefully using all available questions.
  - **#1 Exam Mistake Review & Study Sheet (`ExamAttemptAnswer`, `GET /exam/review/<int:result_id>`, `exam_review.html`, `portal/dashboard.html`)**: Added immediate post-submit Mistake Review across public, lecture quiz, and private exams showing ALL attempted questions with an instant `All Questions` / `Missed Only` toggle, user choice vs canonical answer, bilingual `explanation_en`/`explanation_ku`, linked lecture URLs, and re-open buttons inside `/my-account` (with session/owner/staff access checks cleared cleanly on `/portal/logout`).
  - **#3 Spaced-Repetition "Weak Topics" Practice Mode (`WeakTopicMastery`, `GET/POST /my-account/practice`, `portal/weak_practice.html`, `app/routes/analytics.py`)**: Records missed public Subject/Lecture questions ONLY (never Private Exams) ordered by `last_missed_at DESC, miss_count DESC`, filters by Subject and `5`/`10`/`20` question count, tracks 2-correct-in-a-row mastery without creating `ExamResult` rows, and surfaces Weak Topics Insights to owning Subject Teachers (`/teacher/stats`) and Admins (`/admin/stats`).
  - **#2 Lecture Reading Progress & Bookmarks (`LectureProgress`, `page.html`, `subject.html`, `app/routes/portal.py`, `stats.html`, `teacher/stats.html`, `admin/stats.html`)**: Added manual `Mark as Completed` and `Bookmark` toggles for Portal Students & Guests (`POST /portal/lecture/<id>/toggle-complete`, `/toggle-bookmark`), lecture badges on `subject.html`, progress bars & bookmarked lists on `/my-account`, generalized totals on `/public/stats`, subject-scoped metrics on `/teacher/stats`, and full per-lecture + per-student/guest details on `/admin/stats`.
  - **38-CSV Backup/Restore, Fixes & Localization (`app/routes/analytics.py`, `app/translations/ku/`)**: Expanded export/wipe/Dry-Run Preview/restore to **38 CSVs** (`36_exam_attempt_answers.csv`, `37_weak_topic_mastery.csv`, `38_lecture_progress.csv` plus new randomization/explanation/lock_options columns), fixed `_RESTORE_INSPECT_SPECS` CSV filenames (`3_subject_teachers.csv`..`15_admin_notifications.csv`), translated all 87 Kurdish entries (0 missing, 0 fuzzy, compiled `messages.mo`), and added `tests/test_v0912_phase2.py` (**89/89 tests passing**).

## RECENT CHANGES (v0.9.11)
- **Phase 1 — Foundation & Admin Operations (Alembic, Audit Log, Restore Diff Preview, System Health)**:
  - **#8 Alembic / Flask-Migrate Schema Management (`app/__init__.py`, `migrations/`, `requirements.txt`)**: Added `Flask-Migrate==4.0.7` with `render_as_batch=True`, removed legacy inline `ALTER TABLE` startup loop, and committed clean initial baseline migration (`migrations/versions/`) covering all **38 SQLAlchemy Models**.
  - **#10 Immutable Admin Audit Log (`app/models.py`, `app/routes/helpers.py`, `app/routes/admin.py`, `app/templates/admin/security.html`)**: Added `AdminAuditLog` (`admin_audit_log`), hooked `log_admin_audit()` into sensitive staff/admin actions (teacher approvals/edits/deletes, subject transfers/deletes, student code resets/deletes/bulk-share, email/rule/backup changes), upgraded `/admin/security` to 2 tabs (`Auth & Security Logs` | `Admin Audit Log` with Actor/Action/Date/Search filters, 50/page pagination, and UTF-8-SIG CSV export), and expanded full backup/wipe/restore to **35 CSVs** (`35_admin_audit_logs.csv`).
  - **#9 Dry-Run Restore Diff Preview (`app/routes/analytics.py`, `app/templates/admin/restore_center.html`)**: Upgraded restore into a 2-step flow (`POST /admin/system/restore/preview` -> `POST /admin/system/restore/confirm`) inspecting ZIPs in memory, displaying table-by-table Current vs Backup vs Delta counts + validation blockers, staging validated ZIPs in `instance/pending_restores/`, and auto-saving `instance/auto_backups/pre_restore_*.zip` safety snapshots before wiping.
  - **#11 In-App Health & Diagnostics Panel (`app/templates/admin/health.html`, `app/routes/admin.py`, `app/templates/admin_dashboard.html`)**: Added Admin-only `/admin/health` showing DB dialect & ping latency, email pool quota & cooldowns, auto-backup age/status, open 500s, `instance/` disk usage, runtime/Alembic `head` status, one-click recovery buttons (`/admin/health/clear-cooldowns`), and compact warning banner on Admin HQ.
  - Compiled Kurdish (`ku`) translations (0 missing, 0 fuzzy) and added `tests/test_v0911_phase1.py` (**84/84 tests passing**).

## RECENT CHANGES (v0.9.10)
- **Guided 3-Step Visual No-JSON IF-THEN Automation Builder (`app/automation_engine.py`, `app/routes/admin.py`, `app/templates/admin/emails.html`)**:
  - Added bilingual `FIELD_METADATA`, `CHANNEL_LABELS`, `RECIPIENT_LABELS`, and `build_automation_ui_metadata(subjects)` mapping every automation event field to friendly EN/KU labels, types, and smart `<select>` dropdowns (including live `Subject` options from the database).
  - Replaced the single-page form and raw `Conditions JSON` edit input with a guided 3-step wizard (`1. When & If` → `2. Then & Who` → `3. Message & Preview`), visual condition rows across both Create and Edit forms, `conditions_present=1` clean clearing of conditions, live plain-language IF-THEN sentence preview, clickable placeholder chips, and live EN/KU sample email preview.
  - Upgraded the Rule List with All/Active/Paused filter pills, live search, human-readable bilingual rule cards, and bilingual EN+KU Dry-Run test output.
  - Updated Kurdish (`ku`) `.po` translations (0 missing, 0 fuzzy, compiled `.mo`) and added `test_visual_3step_builder_no_json_and_condition_clearing` (**80/80 tests passing**).

## RECENT CHANGES (v0.9.9)
- **Mobile Bottom Navigation Cleanup (`app/templates/base.html`, `app/static/css/components.css`, `tests/test_v097_features.py`)**:
  - Removed overlapping text labels (`mobile-nav-label`) under mobile bottom nav icons and kept accessible `aria-label`/`title` attributes on each button.
  - Removed the `Feedback` button from `.mobile-bottom-nav`, leaving a clean 4-icon bar (`Home`, `Stats`, `Tools`, `Staff`/`Portal`/`Sign In`), and enlarged the icons by ~20% (`1.5rem`).

## RECENT CHANGES (v0.9.8)
- **Security Hardening & CSRF/IDOR/XSS Fixes (`app/routes/`, `app/templates/`, `config.py`)**:
  - Converted all 6 destructive `GET` delete endpoints (`delete_teacher`, `delete_subject`, `delete_page`, `delete_resource`, `delete_question`, `delete_command`) to `POST`-only with CSRF-protected forms across `admin_dashboard.html`, `teacher/dashboard.html`, `subject.html`, `teacher/builder.html`, and `admin/commands.html`.
  - Fixed Stored XSS in `page.html` (replaced `{{ res.link|safe }}` with strict YouTube/Vimeo `https://` iframe allowlist), removed `script[...]` and `valid_elements: '*[*]'` from TinyMCE in `builder.html` & `admin/edit_about.html`, and replaced inline JS `onclick` string interpolation in `builder.html` with `data-*` attributes.
  - Closed IDORs: masked `student_code` in `/staff/students/lookup` for unlinked accounts (non-admins), required `can_edit_subject()` on `reply_page_comment` and hidden subjects, validated `page_id` ownership in question imports/bulk-save, closed legacy guest-code bypass on student-only exams, filtered hidden subjects out of `/public/stats`, and added same-origin redirect validation (`_safe_next_url` / referrer check).
  - Hardened `config.py` (`MAX_CONTENT_LENGTH=32MB`, `SESSION_COOKIE_HTTPONLY`, `SESSION_COOKIE_SAMESITE='Lax'`, warning when `SECRET_KEY` env is unset), `portal_device_id` `secure` flag, case-insensitive email lookups (`func.lower`), `load_user` `ValueError` guard, `TESTING`-only reset-token cache, and generic public error flashes.
- **InnoDB FK Safety, Atomic 34-CSV Restore & Email/Automation Reliability (`app/models.py`, `app/routes/analytics.py`, `app/email_service.py`, `app/automation_engine.py`, `app/__init__.py`)**:
  - Added explicit `ondelete='CASCADE'` / `ondelete='SET NULL'` constraints across SQLAlchemy models, nullified `AdminNotification.related_question_id` / `UserFeedback` / `PortalNotification` FKs in `delete_subject`/`delete_teacher`, and fixed dialect-guarded auto-migration ordering in `app/__init__.py`.
  - Made 34-CSV `restore_system()` atomic (pre-validate CSVs, single transaction with `flush()` + single `commit()`, stale user cleanup before upsert, 2-pass nested `PageComment` restore, `None` vs `""` sentinel for `admin_email_notif_types`, guarded `.isoformat()`, missing `AdminNotification`/`ErrorReport` columns, `label_ku` `None` preservation, UTC backup filenames, `run_auto_backup.py` exit code, and Bearer/header cron token support).
  - Fixed `email_service.py` (`commit=False` transaction safety, CR/LF subject stripping, `record_server_error()` rollback, grouped `get_email_pool_status()`, lazy template seeding) and `automation_engine.py` (`emit_event` rollback + batched teacher lookup).
- **Performance (N+1), Dark Mode, RTL CSS & Kurdish Translations (`app/static/`, `app/templates/`, `app/translations/`)**:
  - Eliminated N+1 queries across `analytics.py` (`joinedload`), `portal.py`, `teacher.py`, `content.py`, `helpers.py`, and moved `ensure_default_footer_contacts()` out of per-request `inject_locale`.
  - Fixed TinyMCE dark-mode canvas (`oxide-dark` + dark `content_style`), switched `.card-accent` and `.rich-text-content` lists/blockquotes to CSS logical properties (`border-inline-start`, `padding-inline-start`), fixed `100vw` mobile embed rule, wrapped remaining hardcoded English strings in `_()`, and compiled Kurdish `messages.mo` (**79/79 tests passing**).

## RECENT CHANGES (v0.9.7)
- **Unified Guest & Student Model (`Student.is_student`) & Bilingual Guest Profiles (`app/models.py`, `app/routes/portal.py`, `app/templates/admin/guests.html`)**:
  - Unified Guests (`is_student=False`, no Department required) and Students (`is_student=True`) in `student_record` (**37 SQLAlchemy Models total**) with auto-migration from legacy `GuestAccount` rows (`migrate_legacy_guests_to_unified_records()`).
  - Required bilingual `name_en` / `name_ku` and optional bilingual `bio_en` / `bio_ku` on `/portal/signup`, `/my-account/profile`, and Admin Guest/Student creation (`/admin/guests/create` & `/staff/students`).
- **8-Char Code Only Auth, Login-Gated Flows & Auto-Signup (`app/routes/portal.py`, `app/routes/public.py`, `app/templates/portal/access.html`)**:
  - Removed 6-digit OTPs for Guest & Student flows (`/api/email/send-otp` keeps `teacher_apply` and `staff_email` only); Guests & Students sign in using Email + 8-character code directly, plus a **Forgot Code? Email It To Me** (`/portal/forgot-code`) button.
  - Gated Exams, Lecture Quizzes, Hidden Exams, Lecture Comments, and `/feedback` behind login (redirecting to `/portal/access?next=...&reason=...`); entering an unregistered email asks `"Is <email> your real email address?"` -> auto-prefilled Sign Up.
- **Mobile UI/UX, Phone-Friendly Editors, 4-Tab Admin HQ & Dark Mode Fixes (`app/static/css/`, `teacher/builder.html`, `teacher/private_builder.html`, `admin_dashboard.html`)**:
  - Added 5-item labeled mobile nav (`Home`, `Stats`, `Tools`, `Feedback`, `Staff/Portal`), EN/KU lecture language tabs (`lecTabEnBtn`/`lecTabKuBtn`), phone-responsive TinyMCE layout, and interactive **Card View / Table View** toggles on Question Banks and Hidden Exam Banks (auto Card View `<992px`).
  - Reorganized Admin HQ into KPI strip + 4 tabs (`Overview & Alerts`, `Subjects & Curriculum`, `People & Accounts`, `Site & System`) and harmonized dark-mode palette/contrast across forms, modals, badges, and buttons.
- **Teacher Message Opt-Out, Dedicated `/feedback` Page & Admin Footer Contact Manager (`app/routes/teacher.py`, `app/routes/analytics.py`, `app/templates/feedback.html`, `admin/edit_about.html`)**:
  - Added `User.accept_student_messages` toggle (`/teacher/toggle_student_messages`) hiding opted-out teachers from `/my-account` dropdowns and blocking direct portal messages to them while still alerting Admins.
  - Replaced the inline footer feedback modal with `/feedback` (`feedback.html`, showing user feedback history + Admin replies) linked from a customizable button in the footer.
  - Added `FooterContactItem` (`footer_contact_item`) + `SiteInfo('footer_config')` editable via `/admin/edit/about?section=footer` (CRUD, up/down ordering, visibility toggle, display modes, colors/custom hex, layout styles, normalized `mailto:`/`tel:`/`https://` hrefs).
- **Staff Live Lookup / Attach / Guest->Student Promotion & Per-Student Hidden Exams (`app/routes/teacher.py`, `app/routes/content.py`, `app/email_service.py`)**:
  - Added `/staff/students/lookup` & `/staff/students/attach`: linking an existing Student to a new teacher emails `student_new_teacher_assigned` ONLY when `email_notifications_enabled=True`; linking a Guest promotes `is_student=False` -> `True` preserving their exact 8-char code & history and emails `guest_promoted_to_student`.
  - Added `PrivateExamStudent` (`private_exam_student`) & `PrivateExam.restrict_to_assigned_students` with per-student selector + **Select All My Students** on `/teacher/builder/private_exams`; unassigned students receive `403`, and newly assigned students receive `hidden_exam_assigned` emails containing the link + their 8-char code.
- **34-CSV Backup/Restore, Kurdish Localization & Full Regression Verification**:
  - Expanded `/admin/export/full_backup`, `_wipe_all_non_user_tables()`, and `restore_system()` to **34 CSVs** (`33_private_exam_students.csv`, `34_footer_contacts.csv`, backwards compatible with v0.6–v0.9.6 archives).
  - Translated all 296 missing/fuzzy Sorani Kurdish entries (0 missing, 0 fuzzy remaining, compiled `messages.mo`) and added `tests/test_v097_features.py` (**79/79 tests passing**).

## RECENT CHANGES (v0.9.6)
- **Modular "IF-This-Then-Notify/Email" Automation Rule Engine (`app/automation_engine.py`, `app/models.py`)**:
  - Added `AutomationRule` (`automation_rule` table, **35 SQLAlchemy Models total**) storing structured JSON conditions (zero `eval()`), delivery channels (`email` | `in_app` | `both`), recipient targets (`actor` | `subject_teachers` | `all_admins` | `all_teachers` | `custom_email`), bilingual EN/KU templates, `is_critical` (overrides recipient email mute & Quota Guard), `cooldown_minutes`, and execution metrics (`trigger_count`, `last_triggered_at`).
  - Implemented safe condition evaluator (`evaluate_conditions()` supporting `all`/`any` with `eq`, `neq`, `gte`, `lte`, `gt`, `lt`, `contains`, `not_contains`, `is_true`, `is_false`), recipient resolver (`resolve_rule_recipients()`), starter disabled-by-default presets (`ensure_starter_automation_rules()`), and `emit_event()` hooks across `exam_submitted`, `comment_posted`, `comment_replied`, `feedback_submitted`, `feedback_replied`, `teacher_request_submitted`, `student_created`, `guest_registered`, `portal_message_sent`, and `server_error_500`.
- **Admin Visual Rule Builder & Dry-Run Simulator (`/admin/emails?tab=rules`, `app/routes/admin.py`, `app/templates/admin/emails.html`)**:
  - Added 4th tab **`Automation Rules (IF-THEN)`** in `/admin/emails` with dynamic `+ Add Condition` builder, live placeholder hints, preset/custom rule management (`create`, `update`, `toggle`, `delete`), interactive JSON **Dry-Run Simulator** (`POST /admin/emails/rules/<id>/simulate`) previewing match breakdown and EN/KU output with zero side effects, and distinct `automation_rule` badges across Admin, Teacher, and Portal notification boxes.
- **32-CSV Backup, Kurdish Localization & Full Regression Verification**:
  - Expanded `/admin/export/full_backup`, `_wipe_all_non_user_tables()`, and `restore_system()` (`app/routes/analytics.py`) to **32 CSVs** (`32_automation_rules.csv`, backwards compatible with v0.6–v0.9.5 archives).
  - Translated all 67 new/updated Sorani Kurdish strings (0 untranslated/fuzzy remaining, compiled `messages.mo`) and added `tests/test_v096_features.py` (**71/71 tests passing**).

## RECENT CHANGES (v0.9.5)
- **Guest & Student Instant Portal Access, Anti-Hijack Security & Cross-Device Gate (`app/routes/portal.py`, `app/templates/portal/`)**:
  - Added `/portal/access` (linked from `/login` via **Guest & Student Account Portal** plus Guest Sign Up tab at `POST /portal/signup`): asks for Email OR Username alongside the 6-digit Portal OTP in one form with a strict 4-case security policy:
    1. Valid identifier + matching 6-digit OTP -> creates a 1-hour device-bound `PortalAccessToken`, binds `portal_device_id` cookie + 7-day permanent Flask session, and redirects directly to `/my-account` (no login email sent).
    2. Valid identifier + wrong 6-digit OTP -> sends `portal_otp_reminder` to the owner's email and denies access.
    3. Unrecognized identifier + real account's 6-digit OTP -> immediately rotates the real owner's `portal_code`, emails `portal_otp_hijack_warning`, logs `portal_hijack_attempt`, and returns the same generic error as invalid attempts (anti-enumeration).
    4. Both invalid -> logs `portal_login_failed` and returns generic invalid error.
  - Opening the 1-hour `/portal/link/<token>` from a different browser/device prompts for the user's 8-character Guest/Student code (`portal/device_gate.html`, `/portal/link/<token>/verify`).
- **Personal Guest & Student Dashboard (`/my-account`, `app/templates/portal/dashboard.html`)**:
  - Strictly isolated per-user dashboard displaying hidden-by-default 6-digit OTP with **Show / Hide** eye toggle, 8-char code, exam/quiz stats + Chart.js (merging linked Guest history for Students), personal lecture comments + replies, feedback + Admin replies, personal notifications inbox (`PortalNotification`), and self-edit settings (Name, Birth Date, Gender, Preferred Language, Email Notification Toggle).
  - Single **Ask Teacher or Request Change** form (`POST /my-account/message`) lets Guests/Students pick a Teacher and simultaneously notifies both the chosen Teacher (`TeacherNotification`) and Administrators (`AdminNotification` + email mirror).
- **Feedback Replies, Comment Notifications, Admin Inspectors & 31-CSV Backup**:
  - Added `UserFeedback` persistence to `POST /feedback` (`app/routes/public.py`), `/admin/feedback` + strictly Admin-only `POST /admin/feedback/<id>/reply` (`403` for Teachers), `/admin/guests`, `/admin/view_guest/<id>`, `/admin/view_student/<id>`, and `/staff/portal/message` (Admin or authorized Teacher).
  - Hooked `reply_page_comment()` (`app/routes/content.py`) to dispatch `PortalNotification` (`comment_reply`) + email (honoring anonymity & mute toggles), expanded to **34 SQLAlchemy Models** and **31-CSV** backup/restore (`30_user_feedback.csv`, `31_portal_notifications.csv`), translated 130 Sorani Kurdish strings (`0` missing, `.mo` compiled), and added `tests/test_v095_features.py` (**67/67 tests passing**).

## RECENT CHANGES (v0.9.4)
- **Multi-Sender Failover Email Pool & Quota Protection (`app/email_service.py`, `app/models.py`, `app/routes/admin.py`)**:
  - Added `EmailSenderAccount` allowing Admins to register multiple ordered senders (Priority 1 Primary + Priority 2+ Secondary/Failover across Brevo/SendGrid/SMTP/Console) in `/admin/emails` with a combined daily quota progress meter and automatic failover + cooldown when a sender hits `daily_limit` or HTTP `429`/quota errors.
  - Added Quota Guard (`quota_pause_threshold_pct`, default 85%): when combined remaining daily quota drops below threshold, `category='notification'` emails pause (`status='paused_quota'`) so `category='essential'` emails (OTPs, Password Resets, Crash Alerts, Scheduled Backups) continue uninterrupted, plus binary ZIP/attachment support on Brevo/SendGrid/SMTP/Console.
- **Staff Forgot/Reset Password & Admin Email Mirroring (`app/routes/auth.py`, `app/routes/public.py`)**:
  - Added `/forgot-password` and `/reset-password/<token>` (`PasswordResetToken`: single-use SHA-256 30-min token) linked from `login.html`, sending bilingual `password_reset_request` and `password_reset_success` emails.
  - Added Admin notification email mirroring (`mirror_admin_notification_emails()`, `mirror_comment_email_to_admins()`), per-Admin ON/OFF toggle + notification type checkboxes (`DEFAULT_ADMIN_EMAIL_NOTIF_TYPES`), Daily Digest mode (`POST/GET /cron/daily-digest`), and signed 1-click mute (`GET/POST /email/unsubscribe/<token>`).
- **Global 500 Crash Tracker & Rotating Adaptive 6h Auto-Backup (`app/__init__.py`, `app/routes/analytics.py`, `run_auto_backup.py`)**:
  - Registered `@app.errorhandler(500)` recording deduplicated `ErrorReport` records (10-min admin email cooldown) and rendering interactive crash feedback (`errors/500.html`, `POST /error-report/<ref_code>/feedback`) + `/admin/errors` triage tracker (`open`/`investigating`/`resolved` with optional `error_resolved_notice` email).
  - Implemented rotating single-file auto-backup in `instance/auto_backups/` (deletes old backup ZIPs before saving latest), quota-aware adaptive interval extension (2x/4x when remaining quota is low), configurable recipients (`first_admin` / `all_admins` / `custom`), `/cron/auto-backup`, `run_auto_backup.py`, `/admin/backup/send-now`, and `/admin/backup/download-latest`.
- **Mandatory Student Email, Guest↔Student History Linking, Security Log & 29-CSV Backup**:
  - Required real `Student.email` on creation/edit, generated `Student.portal_code`, dispatched `student_account_welcome` emails, and linked prior `GuestAccount` exam results automatically or via `/admin/students/<id>/link_guest` into student statistics.
  - Added `SecurityLog` (`/admin/security`), **31 SQLAlchemy Models** with 25 auto-migrations, **29-CSV** backup/wipe/restore (`23_guest_accounts.csv` before `8_students.csv`, plus `27_email_senders.csv`–`29_security_logs.csv`), 189 new/updated Sorani Kurdish translations (0 remaining) + compiled `messages.mo`, and `tests/test_v094_features.py` (**62/62 tests passing**).

## RECENT CHANGES (v0.9.3)
- **Real Email Confirmation (6-Digit OTP) & Anti-Spam Validation (`app/email_service.py`, `app/routes/public.py`)**:
  - Added `validate_real_email()` rejecting invalid syntax, known disposable email domains (`DISPOSABLE_EMAIL_DOMAINS`), and non-deliverable domains (configurable DNS MX check), plus `POST /api/email/send-otp` dispatching SHA-256-hashed 6-digit OTPs (`EmailVerification`, 15-min expiry, max 5 failed attempts, 30-min session verification cache).
  - Required real email + OTP confirmation across all Guest submissions (Lecture Comments, Global Footer Feedback, Public Exams/Quizzes), Teacher Signup Applications (`/teacher/apply`), and Staff Email Changes/Confirmations (`/teacher/profile/update`, `/teacher/verify_email`), while existing Admins/Teachers default to `email_verified=True` so they are never locked out.
- **Unified Guest Email Identity, Duplicate Rejection & Auto-Emailed 8-Char Code**:
  - Replaced separate optional guest code checkboxes with **one unified `GuestAccount` system**: every verified Guest submission automatically generates and emails one reusable 8-character Guest Code (`guest_unified_code`) valid across Lecture Comments, Footer Feedback, AND Public Exams/Quizzes (while remaining strictly separate from `Student` codes and blocked from `PrivateExam` / student-only exams).
  - If a returning Guest enters a previously used email without their 8-character code, both `/api/email/send-otp` (HTTP `409` `already_used`) and form submissions reject cleanly with a 1-click **Resend My Code** action (`POST /api/guest/resend-code` sending `guest_code_resend`).
  - Backwards compatible with legacy `CommentGuest` and `ExamGuest` records.
- **Admin Automated Emails Center (`/admin/emails`, `app/templates/admin/emails.html`, `app/routes/admin.py`)**:
  - Dedicated 3-tab Admin workspace (**Sender & Provider Settings**, **Automated Email Templates**, **Delivery Logs** + sidebar link in `admin_dashboard.html`) allowing Admins to change the Sender Email/Name, configure **Brevo HTTP API** (300/day free, allowlisted on PythonAnywhere Free & Paid), **SendGrid HTTP API**, **SMTP** (Gmail App Password / custom SMTP), or **Console** simulation mode, send test emails, and inspect/clear `EmailLog` records.
  - Added 6 bilingual (EN & KU, RTL/LTR HTML-wrapped) customizable email templates (`email_verification_otp`, `guest_unified_code`, `guest_code_resend`, `teacher_request_approved`, `teacher_request_rejected`, `staff_account_welcome`), preserving existing API keys/SMTP passwords when blank fields are saved.
- **Schema Auto-Migrations, 26-CSV Backup, Translations & Tests**:
  - Added `GuestAccount`, `EmailSettings`, `EmailTemplate`, `EmailVerification`, `EmailLog` (**27 SQLAlchemy Models total**) and 7 idempotent legacy column `ALTER TABLE` statements in `app/__init__.py`.
  - Expanded Full Backup, Wipe, and Restore to **26 CSVs** (`23_guest_accounts.csv`–`26_email_logs.csv`), translated 113 strings to Sorani Kurdish (0 remaining) + compiled `messages.mo`, and added `tests/test_v093_features.py` (56/56 tests passing).

## RECENT CHANGES (v0.9.2)
- **Tools (`/toolbase`) Fixes & Inline Editing**:
  - Fixed silent single-tool add failure by removing the broken `'submit' in request.form` guard, fixing the `_` loop variable that shadowed `flask_babel.gettext`, adding explicit `form_action` (`add_tool` vs `import_tools`), and flashing WTForms errors visibly.
  - Added `_normalize_tool_url()` (auto-prepends `https://`, blocks `javascript:`/`data:`/`vbscript:`), inline bilingual Edit Tool (`POST /toolbase/edit/<id>`), UTF-8-SIG CSV import with optional Kurdish columns, and dark-mode-safe `btn-outline-primary` link styling.
- **2-Tab About Us & Help Page (`/about`) + Unified Admin Content & Help Manager (`/admin/edit/about`)**:
  - Fixed the silent TinyMCE save lockup by replacing `DataRequired()` on hidden textareas with `Optional()`, adding `novalidate` to `<form>`, and calling `tinymce.triggerSave()` on submit.
  - Redesigned `/about` into 2 tabs: **Tab 1 ("About Us")** and **Tab 2 ("Help")** containing 2 expandable boxes:
    1. **How to Use This Website**: role-based bilingual TinyMCE content (`SiteInfo` keys `'help_guest'`, `'help_teacher'`, `'help_admin'` — Guests see only Guest, Teachers see only Teacher, Admins see all 3 guides together).
    2. **Frequently Asked Questions**: shared expandable box housing a bilingual FAQ accordion (`FaqItem` model).
  - Upgraded `/admin/edit/about` into a unified 5-section manager (`about`, `help_guest`, `help_teacher`, `help_admin`, `faq`) with a 2-box (Question / Answer) bilingual FAQ creator and inline edit/delete routes (`/admin/faq/add`, `/admin/faq/<id>/edit`, `/admin/faq/<id>/delete`).
- **Global Footer Feedback Box -> Admin Notifications**:
  - Added `#site-feedback-footer` and external `#footerFeedbackModal` in `base.html` across all pages, routing `POST /feedback` into `AdminNotification(notification_type='user_feedback')` with distinct styling on `admin_dashboard.html` and `/admin/notifications`.
  - Guests enter comment-style details (with optional 8-char `CommentGuest` code generation) OR reuse their existing 8-char `CommentGuest` code; logged-in staff submit feedback directly with zero extra questions.
- **Self-Healing Auto-Migrations, 22-CSV Backup, Translations & Tests**:
  - Added 9 idempotent legacy `ALTER TABLE` migrations (`user.username_kurdish`, `subject` EN/KU, `resource.title_kurdish`, `system_command` EN/KU, `tool` EN/KU, `site_info.content_kurdish`) in `app/__init__.py`.
  - Added `22_faqs.csv` to `export_full_backup()`, `_wipe_all_non_user_tables()`, and `restore_system()`, updated 76 Kurdish translations (0 remaining) + compiled `messages.mo`, and added `tests/test_v092_features.py` (51/51 tests passing).

## RECENT CHANGES (v0.9.1)
- **Admin Full Teacher Dashboard Inspector & Unread-Only Notification Boxes**:
  - Updated `view_teacher()` (`GET /admin/view_teacher/<id>`) via `_build_teacher_dashboard_context()` so Admins see the complete teacher dashboard (profile, unread inbox, students count, stats/students/notifications links, and subject toggles) and added `?teacher_id=` support for Admin views.
  - Small notification boxes in `admin_dashboard.html` and `teacher/dashboard.html` now show ONLY unread notifications (`is_checked=False` / `is_read=False`), while full read & unread history persists permanently on `/admin/notifications` and `/teacher/notifications`.
- **Comment Modal Fix, Direct Teacher Comments & Optional Comment Guest Codes**:
  - Moved `#commentDetailsModal` in `page.html` outside `.card` backdrop-filter containers and appended it to `document.body` on `DOMContentLoaded` to eliminate modal backdrop stacking/grayed-out lockup.
  - Logged-in Teachers and Admins can post top-level comments and replies directly with no extra questions, honoring anonymity (`From Teacher` / `لە لایەن مامۆستاوە`).
  - Added optional 8-character `CommentGuest` code creation and reuse (`generate_comment_code='1'`, `guest_mode='code'`).
- **Question Bank Save Fix, RTL Removal & Dedicated Hidden Exams Bank**:
  - Fixed `NoneType` `int()` crash in `save_questions_api()` via `_safe_optional_int()` when adding new questions with `page_id=None`.
  - Removed manual `RTL` toggle/column from `QuestionForm`, `builder.html`, `import_preview.html`, and CSV exports (RTL auto-detects from Kurdish text).
  - Added `PrivateExam`, `PrivateQuestion`, and `PrivateExamQuestion` with `/teacher/builder/private_exams` (`teacher/private_builder.html`), multi-link assignments, and Student-Code-gated `/exam/link/<token>` routes.
- **Public Teacher Profiles & Optional Exam Guest Codes**:
  - Added 5 privacy flags on `User` (`profile_public`, `profile_show_name`, `profile_show_bio`, `profile_show_age`, `profile_show_gender`), `/teacher/<id>/profile` (`teacher_profile.html`, 404 when `profile_public=False`), and clickable teacher names on subjects/lessons/comments.
  - Added `ExamGuest` model & opt-in 8-character guest exam codes for public exams/quizzes (strictly separate from `Student` codes and blocked from hidden Student-Code exams).
- **21-CSV Full Backup, Kurdish Translations & Testing**:
  - Upgraded `export_full_backup()` and `restore_system()` to 21 CSVs (`17_private_exams.csv`–`21_exam_guests.csv`), updated 76 new Kurdish strings (0 remaining), compiled `messages.mo`, and added `tests/test_v091_features.py` (46/46 tests pass).

## RECENT CHANGES (v0.9.0)
- **Logical Audit Fixes & Dual-Language Exam Engine**:
  - Fixed live Statistics persistence: `submit_exam()` now persists `ExamResult` rows (`score`, `correct_count`, `total_questions`, `page_id`, `student_record_id`, `taker_name`, `taker_birth_date`, `taker_gender`) so public, teacher, and admin stats update immediately.
  - Fixed partial-answer 100% grading exploit: grades against the full `expected_questions` pool and enforces required fields on `exam.html` (`requestSubmit`/`reportValidity`).
  - Added dual-language Question Bank ("two language faces"): `question_text_kurdish`, `option_a_kurdish`–`option_d_kurdish` in `Question`, spreadsheet bulk editor (`builder.html` / `save_questions_api`), single question form (`QuestionForm`), and CSV export/import (accepting both `'Answer'` and `'Ans'` headers and safe against NaN cells).
  - Fixed `Page.title_kurdish` & `SiteInfo.title_kurdish` DB columns and UI rendering, bilingual homepage search (including Kurdish titles/descriptions), bilingual `/public/stats`, duplicate slug checks on `edit_subject`, Command/Tool CSV NaN sanitization, and `base.html` `main.index` -> `public.index` fallback.
- **Zero-Loss 16-CSV Full Backup & Restore**:
  - Removed the corrupting `.replace('rn', '\n')` string bug in `restore_system()` (words like `learn`, `modern`, `pattern`).
  - Expanded `export_full_backup()` and `restore_system()` to cover all 16 model exports (`1_users.csv` through `16_teacher_notifications.csv`, preserving PK/FK hierarchy) alongside strict bottom-up `_wipe_all_non_user_tables()`.
- **Teacher & Admin View-Only Statistics Hubs**:
  - Added `/teacher/stats` (`teacher/stats.html`) scoped to assigned subjects and linked students, with non-destructive checkbox subject filtering.
  - Added `/admin/stats` (`admin/stats.html`) and `/admin/stats/export` CSV download with subject, teacher, exam-type, taker-type, gender, search, and date-range filters.
- **Code-Based Students & Hidden Student-Only Exams/Quizzes**:
  - Added `Student` (`student_record` table, no login/password) and `StudentTeacher` models managed via `/staff/students`, auto-generating unique `>= 8` char `student_code`s, searchable by EN/KU name, department, or code, and shareable across teachers by Admins (`/admin/students/<id>/teachers`, `/admin/students/bulk_share`).
  - Added `Subject.exam_student_only` and `Page.quiz_student_only` toggles plus `exam_gate.html` and `POST /subject/<slug>/unlock_exam`.
  - Exam/quiz taker form now captures either `Student Code` OR guest details (`taker_name` optional, `taker_birth_date` & `taker_gender` required).
- **Public Teacher Signup Requests, Teacher-to-Admin Messaging & Permanent Notifications**:
  - Added public `/teacher/apply` (`TeacherRequestForm`, `TeacherRequest` model) and Admin approval/rejection hub `/admin/teacher-requests`.
  - Added `POST /teacher/message_admin` (`TeacherToAdminMessageForm`) rendered with distinct primary badge/subtle styling in Admin notifications.
  - Removed 3-day auto-deletion of `AdminNotification` entries; added permanent `/admin/notifications` and `/teacher/notifications` hubs.
- **Redesigned Collapsible Lecture Comments & Anonymous-Aware Teacher Replies**:
  - Collapsed lesson comments behind `#commentsToggleBtn` / `#commentsCollapse` on `page.html`, collecting metadata (`author_name`, `author_birth_date`, optional `personality_info`) in `#commentDetailsModal` when clicking Send.
  - Added threaded Teacher/Admin replies (`POST /subject/<slug>/page/<page_id>/comment/<comment_id>/reply`); anonymous teachers display `"From Teacher"` (`لە لایەن مامۆستاوە`) publicly while Admins see real identity in `/admin/comments`.
  - Replaced individual comment cards in the Admin sidebar with an unread comment counter (`is_read_by_admin`) linking to `/admin/comments`.
- **Complete Kurdish Translations & Testing**:
  - Updated 258 Sorani Kurdish translations (0 remaining) and compiled `.mo`.
  - Updated `tests/test_exam.py` and `tests/test_v080_features.py`, fixed Chart.js `_("Average Score")` `%` formatting crash, and added `tests/test_v090_features.py` (all 38 tests pass).

## RECENT CHANGES (v0.8.0)
- **Complete Kurdish Translations**:
  - Extracted and updated all 98 new/fuzzy strings in `app/translations/ku/LC_MESSAGES/messages.po` (0 untranslated/fuzzy remaining) and compiled `messages.mo`.
- **Teacher & Admin Comment Notification System + Admin Messaging**:
  - Added `TeacherNotification` model (`teacher_id`, `sender_id`, `notification_type`, `title`, `message`, `related_subject_id`, `related_page_id`, `is_read`, `created_at`).
  - Posting a lecture comment now dispatches rich notifications (Subject, Lesson, Author, Birth Date/Age, Optional Bio, Comment, and direct View Lesson link) to both `AdminNotification` and `TeacherNotification` for all teachers assigned to that subject.
  - Added `AdminMessageForm` and `POST /admin/message_teacher` allowing Admins to write messages to a specific teacher or All Teachers; rendered with visually distinct warning/gold styling (`bg-warning-subtle`, `border-warning`) in `teacher/dashboard.html` compared to lecture comment alerts (`border-info`).
  - Added mark-read and dismiss routes for teacher and admin notifications, plus bottom-up cleanup of `TeacherNotification` in `delete_page`, `delete_subject`, `delete_teacher`, `restore_system`, and `wipe_clean`.
- **Admin Notification Box Dark Mode Fix & Direct Subject Edit**:
  - Fixed `admin_dashboard.html` notifications card to use dark-mode-safe Bootstrap 5.3 semantic classes (`card-accent`, `bg-body-tertiary`, `text-body-emphasis`) instead of hardcoded `bg-light`/`text-dark`, and fixed display of `notification_type`, `title`, and `message`.
  - Added an **Edit** button (`/teacher/edit/subject/<id>`) directly on every subject card in `admin_dashboard.html` (and synced `SubjectTeacher` on edit).
- **Staff Birth Date, Optional Bio, Self-Profile Editing & Comment Birth Date**:
  - Added `birth_date` (DATE) and `bio` (TEXT) columns to `User` (`app/models.py`) and `author_birth_date` (DATE) to `PageComment`, with safe auto-migrations in `app/__init__.py`.
  - Replaced raw age input on lecture comments (`CommentForm`, `page.html`) with `author_birth_date` (`<input type="date">`, validated 5–120 years, not in future).
  - Added `TeacherProfileForm` and `POST /teacher/profile/update` so teachers and admins can update their own name, Kurdish name, birth date, optional bio, and password directly from their dashboard.
  - Updated `TeacherSignupForm`, `TeacherEditForm`, `admin_dashboard.html`, and `admin/edit_teacher.html` with optional `birth_date` and `bio`.
- **Testing**:
  - Updated `tests/test_v070_features.py` and added `tests/test_v080_features.py` (30/30 tests passing).

## RECENT CHANGES (v0.7.0)
- **Single Locked Theme (Removed Cyber Command)**:
  - Removed `[data-theme="cyber"]` CSS rules from `app/static/css/variables.css` and `app/static/style.css`.
  - Locked `data-theme="glass"` in `app/templates/base.html`, removed `setTheme()` and Cyber logo attributes, and cleared any legacy `app_theme` in `localStorage`.
  - Removed Interface Theme switcher cards from `admin_dashboard.html` and `teacher/dashboard.html` (Light/Dark mode toggle remains).
- **Multi-Teacher Subject Assignment & Individual Name Visibility**:
  - Added `POST /admin/subject/<subject_id>/teachers` (`manage_subject_teachers`) and collapsible multi-teacher checkbox assignment UI in `admin_dashboard.html`, plus multi-teacher selection in `add_subject()`.
  - Fixed stale/former teacher bug: removing a teacher or transferring a subject via `transfer_subject()` now deletes the former teacher's `SubjectTeacher` row so only currently assigned teachers can appear on `subject.html`.
  - Added per-subject individual visibility toggle `POST /subject/<subject_id>/toggle_my_name` on `teacher/dashboard.html` and synced global `toggle_name_visibility()` with `SubjectTeacher.show_name`.
  - Updated `subject_detail()` and `subject.html` to compute and render `visible_teachers` cleanly without trailing commas or empty labels.
- **Public Lecture Comment System**:
  - Added `PageComment` model (`page_id`, `author_name`, `author_age`, optional `personality_info`, `comment_text`, `created_at`) in `app/models.py` and `CommentForm` in `app/forms.py`.
  - Added `POST /subject/<slug>/page/<page_id>/comment` (rate-limited, CSRF-protected) in `app/routes/public.py` and staff moderation `POST /teacher/comment/delete/<comment_id>` in `app/routes/content.py`.
  - Added `#comments-section` UI in `app/templates/page.html` and bottom-up `PageComment` cleanup in `delete_page`, `delete_subject`, `delete_teacher`, `restore_system`, and `wipe_clean`.
- **Scroll-Preserving Language Toggle on Lesson Pages**:
  - Added floating language toggle button (`#floatingLangToggle`) in `app/templates/page.html`.
  - Added `sessionStorage` scroll-position save/restore logic in `app/templates/base.html` for all `/set-lang/` links so users stay at the same vertical reading position after switching languages.
- **Testing**:
  - Added `tests/test_v070_features.py` covering all 5 features (25/25 tests passing).

## RECENT CHANGES (v0.6.1)
- **Complete Student Removal & Blueprint Cleanup**:
  - Permanently removed `app/routes/student.py` and migrated public course/lecture/exam routes (`/subject/<slug>`, `/subject/<slug>/page/<page_id>`, `/subject/<slug>/exam`, `/subject/<slug>/lecture/<page_id>/quiz`, `/subject/<slug>/exam/submit`) into `app/routes/public.py`.
  - Removed deprecated student models (`Student`, `StudentAnswer`, `StudentPinnedSubject`, `LessonProgress`, `ExamProgress`) from `app/models.py` and simplified `ExamResult` to anonymous subject-level exam scores.
  - Removed deprecated student redirect routes (`/student/login`, `/student/signup`, `/student/settings`, `/admin/students`), `generate_access_code()` helper, and student locale/migration fallbacks in `app/__init__.py`.
  - Updated backup/restore/wipe logic in `app/routes/analytics.py` and template wording to remove all remaining student references.
- **Security, Config & Stability Audit Fixes**:
  - Replaced hardcoded `SECRET_KEY` fallback in `config.py` with `secrets.token_hex(32)` when unset.
  - Replaced hardcoded `debug=True` in `run.py` with `FLASK_DEBUG` environment variable control (defaulting to `False`).
  - Restricted `/test-lang` debug endpoint in `app/routes/public.py` to authenticated admins (`@login_required` + `is_admin`).
  - Added `is_public` visibility checks to `view_page`, `take_exam`, and `submit_exam`, plus subject-ownership validation for `page_id` and submitted question IDs.
  - Fixed `NameError` in `app/routes/teacher.py` (`delete_teacher`, `view_teacher`), added `try/except` + rollback for notification cleanup, fixed bottom-up deletion order (`Question` -> `Resource` -> `Page` -> `SubjectTeacher` -> `Subject`) in `delete_subject` and `delete_teacher`, and synced `SubjectTeacher` on `transfer_subject`.
  - Guarded `import_questions_step1` against empty/NaN answer cells and validated `subject` query params in `builder_info` / `builder_exam`.
  - Verified full test suite: 20/20 tests passing.

## RECENT CHANGES (v0.6.0)
- **Student Accounts & Management Removal**:
  - Removed student sign-up page (`student_signup.html`) and registration route (`/student/signup`).
  - Removed student login page (`student_login.html`) and route (`/student/login`). Deprecated student endpoints gracefully redirect to staff login (`/login`).
  - Removed student management system in Admin HQ: `/admin/students`, `/admin/edit/student/<id>`, `/admin/delete/student/<id>`, `/admin/delete/all/students`, and bulk student CSV import.
  - Removed `StudentForm`, `StudentSignupForm`, `StudentSettingsForm`, and `StudentEditForm` from `app/forms.py`.
  - Removed student analysis in teacher and admin pages: removed `/teacher/analytics`, `/teacher/analytics/student/<id>`, `/teacher/export/grades`, and `/teacher/export/student/answers/<id>`.
  - Removed "Class Insights" card, student ranking, and at-risk calculations from Teacher Dashboard.
  - Removed "Manage Students" and "Global Analytics" buttons from Admin HQ (`admin_dashboard.html`).
  - Removed "Total Students" metric from public stats (`stats.html`), replaced with Total Subjects count.
  - Removed student pinning and lesson progress tracking.
  - Updated exam engine: quizzes and exams can now be taken by visitors/learners without accounts, with instant grade calculation and flash notification feedback.
  - Cleaned up templates: deleted deprecated `app/templates/student/` directory, `student_signup.html`, `student_login.html`, `admin/students.html`, `admin/edit_student.html`, `teacher/analytics.html`, and `teacher/student_detail.html`.
  - Updated and verified test suite: 20/20 tests passing (100% pass rate).

## RECENT CHANGES (v0.5.0)
- **Multi-Teacher & Platform Features**:
  - Multi-teacher support for subjects via `SubjectTeacher` association model.
  - Admin notification system for system operations.
  - Responsive video embedding and mobile optimization.

## RECENT CHANGES (v0.4.4)
- **Teacher Kurdish Name Support**: Added `username_kurdish` field to User model for bilingual teacher name display:
  - `User`: `username_kurdish` (VARCHAR 20, nullable)
  - `TeacherSignupForm`: Added `username_kurdish` field with optional validator
  - `TeacherEditForm`: Added `username_kurdish` field for editing existing teachers
  - Updated `add_teacher()` and `edit_teacher()` routes to save Kurdish names
  - Updated `edit_teacher.html` template with Kurdish name input field
  - Updated `subject.html` to display Kurdish teacher name when locale is 'ku'
  - Added Kurdish translation "ناوی مامۆستا (کوردی)" for the form label

## RECENT CHANGES (v0.4.3)
- **Bilingual Form Enhancement**: Added Kurdish text input fields to all content-related forms:
  - `SubjectForm`: `name_kurdish`, `description_kurdish`
  - `PageForm`: `title_kurdish`
  - `InfoPageForm`: `title_kurdish`
  - `ResourceForm`: `title_kurdish`
  - `ToolForm`: `title_kurdish`, `description_kurdish`
  - `CommandForm`: `title_kurdish`, `description_kurdish`
- **Database Schema Update**: Added Kurdish columns to models:
  - `Subject`: `name_kurdish` (VARCHAR 100), `description_kurdish` (TEXT)
  - `Resource`: `title_kurdish` (VARCHAR 100)
  - `SystemCommand`: `title_kurdish` (VARCHAR 100), `description_kurdish` (TEXT)
  - `Tool`: `title_kurdish` (VARCHAR 100), `description_kurdish` (TEXT)
- **Route Updates**: Updated all create/edit routes to save/load Kurdish fields from forms to database
- **Migration Script**: Created `update_db_v043.py` for safe database schema migration
- **Translation Update**: Added 86 missing translation entries to Kurdish .po file
- **Template Updates**: Updated all relevant templates to display new Kurdish input fields

## 2. FILE STRUCTURE ARCHITECTURE

### File Categories
- **Git only (GitHub Repository)**:
  - Application logic: `app/`, `config.py`, `run.py`, `requirements.txt`
  - Localization files: `babel.cfg`, `app/translations/ku/LC_MESSAGES/messages.po`
  - Git files: `.gitignore`
  - Documentation and Logs: `SKILL.md`, `VersionDetails.txt`
  - Tests: `tests/`

- **Do NOT push to GitHub (One-time/Local only)**:
  - One-time migration scripts (deleted after use)
  - Local `.env` files with credentials
  - Cache folders: `__pycache__/`, `.pytest_cache/`
- **PythonAnywhere only (Server Production)**:
  - Production `.env` (contains actual production databse credentials and secrets)
  - Server logs (automatically generated by PythonAnywhere)
- **Local only (Development Machine)**:
  - Local `.env` (local dev secrets)
  - Virtual environments: `.venv_safe/`, `.venv_test/`

StatInfoProject_PlayGround (Project Root)
├── SKILL.md                  # This knowledge base
├── config.py                 # Production Config (MySQL connection + Pool Recycling)
├── requirements.txt          # Deps: Pandas, OpenPyXL, PyMySQL, Flask-Login
├── run.py                    # WSGI Entry Point
├── run_auto_backup.py        # CLI Runner for Scheduled Auto-Backups
├── run_email_worker.py       # CLI Worker for Asynchronous Email Queue (Batch & Loop)
├── Elite-Prompter-Agent.md   # AI Prompt Engineering Guide
└── app/
    ├── __init__.py           # App Factory, Blueprints, ProxyFix, Limiter, Throttled Schedulers
    ├── automation_engine.py  # Modular IF-THEN Rule Engine, Evaluators & Dry-Run Simulator
    ├── email_service.py      # Real Email Validation, 6-Digit OTP, Queue Routing & Multi-Provider Dispatch
    ├── models.py             # Database Schema (Source of Truth)
    ├── forms.py              # WTForms definitions
    ├── selective_export.py   # Admin-Only Ultra-Detailed 40-Table Selective CSV/ZIP Export Engine
    ├── selective_import.py   # Admin-Only 40-Table Selective CSV/Excel Import, Diff & Pre-Backup Engine
    ├── routes/               # Blueprint Architecture (Modular Routing)
    │   ├── __init__.py        # Blueprint registry
    │   ├── admin.py          # Admin management routes
    │   ├── analytics.py      # Analytics and reporting
    │   ├── auth.py           # Authentication (login/logout)
    │   ├── content.py        # Content management (subjects, pages, questions)
    │   ├── helpers.py        # Utility functions
    │   ├── portal.py         # Guest/Student Portal, Anti-Hijack OTP, Personal Dashboard & Feedback Replies
    │   ├── public.py         # Public routes (homepage, about, stats, courses, exams)
    │   ├── teacher.py        # Teacher dashboard and tools
    │   └── toolbase.py       # External tools management
    ├── static/
    │   ├── style.css         # CSS Variables for Themes (Glass/Cyber)
    │   ├── Logo/             # Branding Assets
    │   │   ├── Light_CyberCommand.svg
    │   │   ├── light_AcademicGlass.svg
    │   │   ├── Dark_CyberCommand.svg
    │   │   └── Dark_AcademicGlass.svg (Default Favicon)
    │   └── uploads/          # (Unused - We use text links for external resources)
    ├── translations/         # Babel Translations (.po, .mo files)
    └── templates/
        ├── about.html        # Editable Bilingual CMS Page
        ├── admin_dashboard.html # Admin HQ Dashboard
        ├── base.html         # Master Layout (MathJax, Navbar, Flash, Favicon, Locked Glass Theme)
        ├── exam.html         # Taking Bilingual Exam / Quiz Interface
        ├── exam_gate.html    # Student Code Gate for Hidden Exams/Quizzes
        ├── forgot_password.html # Staff Forgot Password Request
        ├── index.html        # Public Homepage & Bilingual Search
        ├── login.html        # Staff Login
        ├── page.html         # Lecture View (Video/Resources/Text/Collapsible Comments)
        ├── reset_password.html  # Staff Password Reset Form
        ├── setup.html        # Initial Headmaster Setup
        ├── stats.html        # Public Analytics
        ├── subject.html      # Subject Overview & Syllabus
        ├── teacher_apply.html # Public Teacher Signup Request Form
        ├── teacher_profile.html # Public Teacher Profile (Respecting Privacy Switches)
        ├── toolbase.html     # Bilingual External Tools Directory
        ├── unsubscribe.html  # Signed 1-Click Notification Email Mute
        ├── errors/
        │   └── 500.html      # Global 500 Error & User Crash Feedback Page
        ├── portal/
        │   ├── access.html       # Guest/Student Sign In & Guest Sign Up Portal
        │   ├── dashboard.html    # Isolated Personal Dashboard & Admin Inspector View
        │   └── device_gate.html  # Cross-Device 8-Char Code Confirmation Gate
        ├── admin/
        │   ├── commands.html         # System Documentation Hub
        │   ├── comments.html         # Lecture Comments Moderation & Reply Hub
        │   ├── edit_about.html       # Bilingual About & Help Editor
        │   ├── edit_teacher.html     # Edit Staff Account
        │   ├── emails.html           # Automated Emails Center (Pool, Settings, Auto-Backup, Rules, Templates, Logs)
        │   ├── errors.html           # Server Error (500) Crash Tracker
        │   ├── feedback.html         # User Feedback & Admin-Only Reply Hub
        │   ├── guests.html           # Admin Guest Accounts Directory & Inspector Links
        │   ├── import_preview.html   # Batch Import Confirmation UI
        │   ├── notifications.html    # Permanent Admin Notifications Hub
        │   ├── restore_center.html   # 40-CSV Backup/Restore & Wipe Center
        │   ├── security.html         # Security & Audit Trail Log
        │   ├── selective_export.html # Admin-Only Ultra-Detailed Selective CSV/ZIP Export Center
        │   ├── selective_import.html # Admin-Only Interactive Selective CSV/Excel Import & Inline Editor
        │   ├── stats.html            # Detailed Admin Statistics & CSV Export
        │   └── teacher_requests.html # Teacher Signup Request Approval Queue
        └── teacher/
            ├── builder.html          # Lecture Editor & Bilingual Question Bank Spreadsheet
            ├── dashboard.html        # Teacher Workspace & Profile Hub (Also Admin Inspector View)
            ├── edit_student.html     # Edit Code-Based Student Record
            ├── notifications.html    # Teacher Notifications Hub
            ├── private_builder.html  # Hidden Exam Bank Sheet & Auto-Generated Multi-Links
            ├── stats.html            # Teacher-Scoped Statistics Hub
            └── students.html         # Code-Based Student Roster & Admin Sharing
3. DATABASE SCHEMA (STRICT RULES)

Database Engine: MySQL (Production) / SQLite (Dev).
Constraint: InnoDB Engine (Enforces Foreign Keys).

Models & Fields (43 SQLAlchemy Models)

- User: id, username (String 100), username_kurdish (String 100, nullable), email, email_verified (Bool, default=True), email_notifications_enabled (Bool, default=True), accept_student_messages (Bool, default=True), admin_email_notif_types (Text, nullable CSV list), email_digest_mode (String 20, 'instant'|'daily'), password_hash, gender (String 20, nullable), is_admin (Bool), show_name_on_subject (Bool, default=False), preferred_lang (String, default='en'), birth_date (Date, nullable), bio (Text, nullable), profile_public (Bool, default=True), profile_show_name (Bool, default=True), profile_show_bio (Bool, default=True), profile_show_age (Bool, default=True), profile_show_gender (Bool, default=True).
- TeacherRequest (`teacher_request`): id, name_en, name_ku, email, password_hash, gender, birth_date, bio (nullable), reason, status ('pending' | 'approved' | 'rejected'), reviewed_by_id (FK user.id), reviewed_at, admin_note, created_at.
- Subject: id, name, name_kurdish (VARCHAR 100, nullable), slug, description, description_kurdish (TEXT, nullable), teacher_id (FK user.id), is_public (Bool, default=True), exam_student_only (Bool, default=False), exam_shuffle_questions (Bool, default=False), exam_shuffle_options (Bool, default=False), exam_question_limit (Int, nullable).
- SubjectTeacher: id, subject_id (FK subject.id), teacher_id (FK user.id), is_primary (Bool), show_name (Bool, default=True), added_at. Unique (subject_id, teacher_id).
- Page (Lecture): id, title (VARCHAR 200), title_kurdish (VARCHAR 200, nullable), content_body (HTML), content_body_kurdish (HTML), subject_id (FK subject.id), quiz_student_only (Bool, default=False), quiz_shuffle_questions (Bool, default=False), quiz_shuffle_options (Bool, default=False), quiz_question_limit (Int, nullable). Relationship: resources (Cascade Delete), questions (Backref), comments (Order by created_at).
- Resource: id, title, title_kurdish (VARCHAR 100, nullable), link, page_id (FK page.id).
- Question: id, question_text, option_a..option_d, question_text_kurdish (nullable), option_a_kurdish..option_d_kurdish (nullable), correct_answer, subject_id (FK subject.id), page_id (Nullable FK page.id), is_kurdish (Bool legacy), lock_options (Bool, default=False), explanation_en (Text, nullable), explanation_ku (Text, nullable).
- PrivateExam (`private_exam`): id, subject_id (FK subject.id), title, title_kurdish, access_token (String 32, unique), is_active (Bool), restrict_to_assigned_students (Bool, default=True), shuffle_questions (Bool, default=False), shuffle_options (Bool, default=False), question_limit (Int, nullable), created_by_id (FK user.id), created_at.
- PrivateExamStudent (`private_exam_student`): id, private_exam_id (FK private_exam.id), student_id (FK student_record.id), assigned_at. Unique (private_exam_id, student_id).
- PrivateQuestion (`private_question`): id, subject_id (FK subject.id), question_text, question_text_kurdish, option_a..d, option_a_kurdish..d_kurdish, correct_answer, lock_options (Bool, default=False), explanation_en (Text, nullable), explanation_ku (Text, nullable), created_at.
- PrivateExamQuestion (`private_exam_question`): id, private_exam_id (FK private_exam.id), private_question_id (FK private_question.id). Unique (private_exam_id, private_question_id).
- Student (`student_record`): id, is_student (Bool, default=True; False = Guest), name_en, name_ku, email (String 120, unique, nullable), email_verified (Bool), email_notifications_enabled (Bool), preferred_lang (String 10), portal_code (String 16, unique, nullable), birth_date (Date), gender, department_en, department_ku, bio_en (Text, nullable), bio_ku (Text, nullable), student_code (String 16, unique, >= 8 chars), linked_guest_account_id (FK guest_account.id, nullable), created_by_id (FK user.id), created_at.
- StudentTeacher (`student_teacher`): id, student_id (FK student_record.id), teacher_id (FK user.id), assigned_at. Unique (student_id, teacher_id).
- GuestAccount (`guest_account`): legacy table auto-migrated on startup to `Student(is_student=False)` (kept for backward compatibility with older backups).
- CommentGuest (`comment_guest`): id, guest_code (String 16, unique), email (nullable legacy), author_name, author_birth_date (Date), personality_info, created_at.
- ExamGuest (`exam_guest`): id, guest_code (String 16, unique), email (nullable legacy), taker_name, taker_birth_date (Date), taker_gender, created_at.
- ExamResult: id, score (0-100), correct_count (nullable), total_questions (nullable), date_submitted, subject_id (FK subject.id), page_id (Nullable FK page.id), private_exam_id (Nullable FK private_exam.id), student_record_id (Nullable FK student_record.id), guest_account_id (Nullable FK guest_account.id), exam_guest_id (Nullable FK exam_guest.id), taker_name (nullable), taker_email (nullable), taker_birth_date (nullable), taker_gender (nullable).
- PageComment (`page_comment`): id, page_id (FK page.id), parent_id (Self-FK page_comment.id, nullable), author_user_id (FK user.id, nullable), student_record_id (FK student_record.id, nullable), guest_account_id (FK guest_account.id, nullable), comment_guest_id (FK comment_guest.id, nullable), is_teacher_reply (Bool), is_read_by_admin (Bool), author_name, author_email (nullable), author_birth_date (Date), author_age (Integer, nullable legacy), personality_info (TEXT, nullable), comment_text (TEXT), created_at.
- AdminNotification: id, notification_type ('question_added' | 'question_edited' | 'page_added' | 'page_edited' | 'teacher_message' | 'teacher_request' | 'comment_added' | 'user_feedback' | 'error_report' | 'account_change_request' | 'portal_message' | 'backup_alert' | 'automation_rule'), title, message, actor_type, actor_id, actor_name, related_subject_id, related_page_id, related_question_id, is_checked, checked_at, delete_scheduled_at, is_deleted, created_at (small box displays unread only; `/admin/notifications` persists until deleted).
- TeacherNotification: id, teacher_id (FK user.id), sender_id (FK user.id, nullable), notification_type ('comment' | 'admin_message' | 'portal_message' | 'automation_rule'), title, message, related_subject_id, related_page_id, is_read, created_at (small box displays unread only; `/teacher/notifications` persists until deleted).
- SiteInfo: id, key ('about' | 'help_guest' | 'help_teacher' | 'help_admin' | 'footer_config'), title, title_kurdish (VARCHAR 200, nullable), content, content_kurdish (HTML, nullable), last_updated.
- FooterContactItem (`footer_contact_item`): id, item_type, label_en, label_ku, value, url, icon_class, display_mode, color_style, custom_color, is_visible, sort_order, created_at.
- FaqItem (`faq_item`): id, question, question_kurdish (nullable), answer, answer_kurdish (nullable), sort_order (Integer, default=0), created_at.
- EmailSettings (`email_settings`): id, provider ('brevo_api' | 'sendgrid_api' | 'smtp' | 'console'), sender_email, sender_name, api_key (nullable), smtp_host, smtp_port, smtp_username, smtp_password, smtp_use_tls, smtp_use_ssl, check_mx_records, require_email_verification, auto_backup_enabled, backup_interval_hours, backup_recipient_mode, backup_custom_emails, backup_cron_token, last_auto_backup_at, last_backup_filename, last_backup_size_kb, last_backup_status, quota_pause_threshold_pct, last_digest_sent_at, updated_at.
- EmailSenderAccount (`email_sender_account`): id, label, priority, provider, sender_email, sender_name, api_key, smtp_host, smtp_port, smtp_username, smtp_password, smtp_use_tls, smtp_use_ssl, daily_limit, is_active, cooldown_until, last_error, created_at.
- EmailTemplate (`email_template`): id, template_key (unique), name_en, name_ku, description_en, description_ku, subject_en, subject_ku, body_en, body_ku, placeholders_hint, is_enabled, updated_at.
- EmailVerification (`email_verification`): id, email, purpose ('guest' | 'teacher_apply' | 'staff_email'), code_hash (SHA-256), is_used (Bool), attempts (Int), expires_at, created_at.
- EmailLog (`email_log`): id, recipient_email, sender_email, sender_account_id (FK email_sender_account.id, nullable), template_key, email_category ('essential' | 'notification'), subject, body_preview, provider, status ('sent' | 'simulated' | 'paused_quota' | 'failed'), error_message, created_at.
- PasswordResetToken (`password_reset_token`): id, user_id (FK user.id), token_hash (SHA-256, unique), is_used (Bool), expires_at, created_at.
- ErrorReport (`error_report`): id, ref_code (unique), fingerprint, status_code, request_path, request_method, error_type, error_message, traceback_text, user_role, user_id, guest_account_id, student_record_id, reporter_email, user_feedback, hit_count, status ('open' | 'investigating' | 'resolved'), admin_note, resolved_by_id (FK user.id), resolved_at, last_emailed_at, created_at.
- SecurityLog (`security_log`): id, event_type, actor_label, actor_email, ip_address, details, created_at.
- PortalAccessToken (`portal_access_token`): id, account_type ('guest' | 'student'), account_id, token_hash (SHA-256, unique), device_hash (SHA-256), expires_at, created_at.
- UserFeedback (`user_feedback`): id, guest_account_id (FK guest_account.id, nullable), student_record_id (FK student_record.id, nullable), user_id (FK user.id, nullable), author_name, author_email, source_page, feedback_text, admin_reply, replied_by_id (FK user.id, nullable), replied_at, created_at.
- PortalNotification (`portal_notification`): id, recipient_type ('guest' | 'student'), guest_account_id (FK guest_account.id, nullable), student_record_id (FK student_record.id, nullable), notification_type ('comment_reply' | 'feedback_reply' | 'staff_message' | 'automation_rule'), title, message, sender_user_id (FK user.id, nullable), related_url, is_read, created_at.
- AutomationRule (`automation_rule`): id, name, description, trigger_event, match_mode ('all' | 'any'), conditions_json, action_channels ('email' | 'in_app' | 'both'), recipient_target ('actor' | 'subject_teachers' | 'all_admins' | 'all_teachers' | 'custom_email'), custom_recipients, delivery_mode ('queue' | 'immediate'), subject_en, subject_ku, body_en, body_ku, is_critical (Bool), cooldown_minutes (Int), is_enabled (Bool), is_preset (Bool), preset_key (unique), trigger_count, last_triggered_at, created_by_id (FK user.id), created_at, updated_at.
- AdminAuditLog (`admin_audit_log`): id, actor_user_id (FK user.id), actor_name, actor_email, action_type, target_type, target_id, summary, details_json, ip_address, created_at.
- ExamAttemptAnswer (`exam_attempt_answer`): id, exam_result_id (FK exam_result.id), question_id (FK question.id, nullable), private_question_id (FK private_question.id, nullable), selected_option, correct_option, is_correct, created_at.
- WeakTopicMastery (`weak_topic_mastery`): id, student_record_id (FK student_record.id), question_id (FK question.id), subject_id (FK subject.id), miss_count, practice_correct_streak, is_mastered, last_missed_at, last_practiced_at. Unique (student_record_id, question_id).
- LectureProgress (`lecture_progress`): id, student_record_id (FK student_record.id), page_id (FK page.id), subject_id (FK subject.id), is_completed, is_bookmarked, completed_at, updated_at. Unique (student_record_id, page_id).
- EmailQueueJob (`email_queue_job`): id, recipient_email, subject, text_body, html_body, template_key, email_category ('essential' | 'notification'), unsubscribe_token, lang, bypass_quota (Bool), status ('pending' | 'processing' | 'retry' | 'sent' | 'dead_letter'), attempts (Int), max_retries (Int), next_attempt_at, last_error, sent_at, created_at, updated_at.
- SubjectBookmark (`subject_bookmark`): id, student_record_id (FK student_record.id), subject_id (FK subject.id), is_locked (Bool, default=False), locked_by_teacher_id (FK user.id, nullable), created_at. Unique (student_record_id, subject_id).
- SystemCommand: id, title, title_kurdish (VARCHAR 100, nullable), command_text, description, description_kurdish (TEXT, nullable). Bulk Import Supported via `/admin/system/commands/import`.
- Tool: id, title, title_kurdish (VARCHAR 100, nullable), link, description, description_kurdish (TEXT, nullable), created_at.

4. CRITICAL LOGIC PATTERNS
A. The "Bottom-Up" Deletion Protocol (Anti-Crash)

To prevent IntegrityError 1451 (Foreign Key Fails), ALWAYS delete in this order:

StudentAnswers (The leaves)

ExamResults (The branches)

Questions / Resources

Pages / Lectures

Subjects / Students

Users (The trunk)

B. The "Ghost Exam" Filter

When rendering student history (student_detail_view in routes.py), verify:
if len(result.answers) > 0.

If an exam result exists but has 0 answers (because questions were deleted), it is a "Ghost".

Action: Do not render card. Optionally delete the record silently.

C. Bulk Import Engine (Memory-Only)

Workflow: User uploads file -> Pandas reads stream -> Preview Rendered -> User Confirms -> JSON sent to Backend -> DB Commit.

Constraint: Never save uploaded files to static/uploads to save disk quota.

Encoding: Always use utf-8-sig (BOM) for CSV read/write to support Kurdish characters in Excel.

Strict Quoting: Use csv.QUOTE_ALL to prevent commas in questions from breaking columns.

D. The "Keep-Alive" Heartbeat

Route: /keep_alive.

Function: Returns simple JSON. Used by UptimeRobot to ping every 5 minutes.

Goal: Prevents PythonAnywhere from putting the WSGI process to sleep (Cold Start prevention).

E. Dual-Mode Exam Engine

Route: take_exam(slug, page_id=None)

Logic:

If page_id exists: Query Question.query.filter_by(page_id=page_id). (Lecture Quiz).

If page_id is None: Query Question.query.filter_by(subject_id=subject.id). (Final Exam).

If page_id is None: Query Question.query.filter_by(subject_id=subject.id). (Final Exam).

F. Full System Restore Strategy (Zero-Loss 40-CSV Backup)

Routes: `/admin/export/full_backup` (ZIP download), `/admin/system/restore` (UI: `restore_center.html` with Step-1 Preview `/admin/system/restore/preview` -> Step-2 Confirm `/admin/system/restore/confirm`), & `/admin/import/selective` (`selective_import.html`).

Logic:
1. Wipe: `_wipe_all_non_user_tables()` deletes rows in strict InnoDB bottom-up FK order, then `1_users.csv` upserts/syncs users safely.
2. Rehydrate: Streams UTF-8-SIG CSVs from the backup ZIP, normalizing line endings cleanly (`\r\n`/`\r` -> `\n` without touching `rn` substrings).
3. Strict Dependency Order (40 CSVs):
   `1_users.csv` -> `14_teacher_requests.csv` -> `2_subjects.csv` -> `3_subject_teachers.csv` -> `23_guest_accounts.csv` -> `8_students.csv` -> `13_student_teachers.csv` -> `4_pages.csv` -> `5_resources.csv` -> `6_questions.csv` -> `17_private_exams.csv` -> `18_private_questions.csv` -> `19_private_exam_questions.csv` -> `33_private_exam_students.csv` -> `20_comment_guests.csv` -> `21_exam_guests.csv` -> `7_results.csv` -> `12_comments.csv` (parents before replies) -> `9_commands.csv` -> `10_siteinfo.csv` -> `34_footer_contacts.csv` -> `11_tools.csv` -> `15_admin_notifications.csv` -> `16_teacher_notifications.csv` -> `22_faqs.csv` -> `24_email_settings.csv` -> `27_email_senders.csv` -> `25_email_templates.csv` -> `26_email_logs.csv` -> `28_error_reports.csv` -> `29_security_logs.csv` -> `30_user_feedback.csv` -> `31_portal_notifications.csv` -> `32_automation_rules.csv` -> `35_admin_audit_logs.csv` -> `36_exam_attempt_answers.csv` -> `37_weak_topic_mastery.csv` -> `38_lecture_progress.csv` -> `39_email_queue_jobs.csv` -> `40_subject_bookmarks.csv`.

Backup Compatibility: Backwards compatible with v0.6–v0.9.15 backup ZIPs while preserving 100% of v1.0.0 fields and foreign keys.

G. The Translation Toggle Fix (v2.x)

- `select_locale()` in `__init__.py`: Session ALWAYS takes priority over DB `preferred_lang`. If `session['lang']` is set, return it immediately without querying the DB.
- **CRITICAL**: Flask-Babel caches locale on first access. Must call `flask_babel.refresh()` in `/set_lang/<lang>` route after session update to force cache refresh.
- Added `has_request_context()` checking in `select_locale()` to prevent RuntimeError when accessing session outside request context.
- The canonical Kurdish locale identifier is `ku`. This string must be consistent across `select_locale()`, `set_lang()` route, and all Jinja2 comparisons in `base.html`.
- Always run `pybabel compile -d app/translations` after editing `.po` files.
- Debug endpoint `/test-lang` provides real-time translation verification and locale debugging information.

5. UI/UX STANDARDS

Bilingual Support:

Questions marked is_kurdish=True must have CSS class .rtl-question.

CSS in exam.html handles flex-direction reversal and text alignment.

Brand Name Consistency:
The brand name "StatInfoProject" must be wrapped in a container (e.g., `<div>`) with `style="direction: ltr !important;"` in the navbar. This prevents Bootstrap's RTL flexbox from reversing the character order in Kurdish mode while allowing "StatInfo" (white) and "Project" (green) to be styled independently.

Rich Text Editor (TinyMCE) Standards:
We use TinyMCE configured with open-source settings to mimic MS Word.
- Always include the full suite of open-source plugins (e.g. `anchor`, `pagebreak`, `wordcount`).
- Use `content_style` to constrain the editor body to `max-width: 21cm` and `min-height: 29.7cm` (A4 proportions) on a grey `#f0f2f5` html background to simulate a physical page.
- Enable `browser_spellcheck`, full `menubar`, and `contextmenu`.
- **Video Support**: Added mobile-responsive video embedding with auto-detection for YouTube/Vimeo URLs.
- **Mobile Optimization**: Videos automatically wrapped in responsive containers with 16:9 aspect ratio and proper mobile scaling.
- **Toolbar Enhancement**: Added "Video" and "Responsive Video" buttons to TinyMCE toolbar for easy video embedding.

Dark Mode:

Use var(--bg-body) and var(--text-main) CSS variables.

Never use hardcoded #fff or #000 for text/backgrounds.

Use text-body-emphasis instead of text-dark.

Mobile Responsive:

mjx-container { overflow-x: auto } (MathJax scroll).

img { max-width: 100% !important; height: auto } (Prevent image blowout).

**Video Responsive**: All embedded videos automatically use responsive containers with 16:9 aspect ratio. Videos scale properly on mobile devices with Bootstrap 5 breakpoints. Support for YouTube, Vimeo, and direct embeds with mobile-optimized loading.

6. MAINTENANCE COMMANDS CHEAT SHEET

Execute these in the PythonAnywhere Bash Console.

Database Operations (Python Shell)
code
Python
download
content_copy
expand_less
# 1. Safe Schema Update (Create missing tables)
from app import create_app, db
app = create_app()
with app.app_context():
    db.create_all()
exit()

# 2. Nuclear Reset (WIPE ALL DATA)
from app import create_app, db
app = create_app()
with app.app_context():
    db.drop_all()
    db.create_all()
exit()
Server Operations (Bash)

Activate Env: workon my-virtualenv

Sync Code: git pull

Install Libs: pip install --no-cache-dir -r requirements.txt

Clear Cache: rm -rf ~/.cache/pip

Access SQL: mysql -u StatInfoProject -h StatInfoProject.mysql.pythonanywhere-services.com -p 'StatInfoProject$school_db'

Custom Scripts

Fix Grading Error: python regrade_all.py (Scans all answers against current Question Answer Key and updates scores).

Convert SQL to Backup: python convert_sql_to_backup.py (Converts database to CSV backup format).

Update Database Schema: python update_db.py (Handles database migrations).

Update Database Schema v0.4.3: python update_db_v043.py (Adds Kurdish bilingual columns to Subject, Resource, SystemCommand, and Tool tables).

Fix Quote Encoding: python fix_quotes.py (Fixes Kurdish character encoding issues).

Add Subject Public Flag: python add_subject_is_public.py (Adds is_public column to subjects).

Drop Group ID: python drop_group_id.py (Removes deprecated group_id column).

Compile Translations: pybabel compile -d app/translations (Compiles .po files to .mo for Kurdish translations).

7. ERROR DICTIONARY

Error 1451 (IntegrityError): You tried to delete a parent row (like a Student or Question) without deleting the children (Answers) first. See "Bottom-Up Deletion".

Error 500 (Internal Server): Usually a Jinja template trying to access a variable that wasn't passed by routes.py. Check route context.

Error 2013 (Lost Connection): MySQL timeout. Ensure pool_recycle: 280 is in config.py.


## 8. DEPLOYMENT AUTOMATION
**Git Credentials:**
- Username: `havin231`
- Token: Configured via GitHub Personal Access Token (stored in Git credentials / environment).

**Auto-Push Protocol:**
After every significant change, run:
```bash
git add .
git commit -m "feat: [Description of change]"
git push
```
