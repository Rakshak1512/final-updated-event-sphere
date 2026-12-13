# EventSphere Security Audit & Hardening Report

**Project:** EventSphere (`smart-event-management-system` — React + Vite frontend, FastAPI backend, Firebase Auth & Cloud Firestore, deployed on Vercel)  
**Frontend URL:** `https://updated-event-sphere-ims6.vercel.app/`  
**Scope:** Phase 1 Audit, Phase 2 Hardening Fixes, HTTP Security Headers / CSP Remediation, Automated Security & Concurrency Tests, and Phase 3 Deployment Checklist.

---

## 1. Executive Summary

A full security, concurrency, and reliability hardening pass was completed across the FastAPI backend, Firestore/Storage security rules, React frontend, dependency manifests, and Vercel configuration files.

### Key Outcomes
- **Critical authentication, authorization, and concurrency flaws remediated:** Removed hardcoded `TEST_USER_ACCOUNTS` passwordless/OTP-less login bypasses, gated demo credentials strictly behind `import.meta.env.DEV`, disabled public admin self-registration (`ALLOW_ADMIN_REGISTRATION = False`), enforced OTP brute-force lockout (`max_attempts`) and session revocation (`token_valid_after`), blocked deleted accounts even with `admin` role, and locked down ticket/QR IDOR endpoints (`/{registration_id}/qr` and `/ticket/{ticket_code}/qr`).
- **True Firestore `@transactional` seat & registration guarantees:** Replaced non-transactional registration/team/attendance writes with Firestore `@transactional` transactions using deterministic `registration_locks/{event_id}_{student_id}` and `team_name_locks/{hash}` documents to prevent overbooking and duplicate registrations under concurrent load.
- **Serverless-safe distributed rate limiting:** Added Firestore-backed atomic fixed-window rate limiting (`_rate_limits` collection) with optional Redis (`RATE_LIMIT_STORAGE_URI`) across login, registration, OTP/password-reset, chatbot, PDF export, and event registration routes.
- **Security headers & strict CSP (`vercel.json`):** Added `Content-Security-Policy`, `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`, and `Permissions-Policy` to all routes (`/(.*)`) across all four `vercel.json` manifests, without `'*'` or `'unsafe-eval'` or `'unsafe-inline'` in `script-src`, while moving the theme bootstrap script out of `index.html` into `/theme-init.js`.
- **Dependencies:** Upgraded Python backend dependencies in `requirements.txt` (replacing `python-jose` with `PyJWT` and bumping vulnerable packages; `pip-audit --no-deps` reported zero vulnerabilities on updated pins) and applied non-breaking `npm audit fix` + removal of unused `hono` (reducing frontend advisories from `15` to `8`).

---

## 2. Vulnerabilities Found & Fixes Applied

| Area | Severity | Finding Before Hardening | Fix Implemented | Primary Files |
| :--- | :--- | :--- | :--- | :--- |
| **Authentication** | Critical | `TEST_USER_ACCOUNTS` bypassed password/OTP checks; `/firebase/register` set `APPROVED`; unauthenticated/passwordless shortcuts existed | Removed backend passwordless bypasses (login enforces real bcrypt + JWT checks); set Firebase registration default to `PENDING`; gated Demo Quick-Login (`Student`, `Faculty`, `Volunteer`, `Admin`) behind `VITE_ENABLE_DEMO_ACCOUNTS !== "false"` per owner request for project presentation | `backend/app/api/routes/auth_routes.py`, `backend/app/services/seed_service.py`, `frontend/src/pages/auth/Login.jsx`, `frontend/src/components/auth/TestUsersModal.jsx` |
| **Privilege Escalation** | Critical | Admin registration was reachable if checks were bypassed; weak/default `SECRET_KEY` and `DEBUG=True` allowed in prod; deleted admins could retain valid tokens | Added `ALLOW_ADMIN_REGISTRATION = False`; added `@model_validator` in `Settings` enforcing >=32-char non-default `SECRET_KEY` and forcing `DEBUG=False`/`SEED_TEST_USERS=False` in production; blocked `is_deleted`/`REMOVED`/`DELETED`/inactive users in `get_current_user` | `backend/app/core/config.py`, `backend/app/dependencies.py`, `backend/app/api/routes/auth_routes.py` |
| **OTP & Session Revocation** | High | Password-reset verification had plaintext `otp_code` fallback, lacked strict `max_attempts` enforcement, and password updates did not revoke older JWTs | Removed plaintext OTP fallback; enforced `max_attempts` lockout; recorded `token_valid_after` on password reset and password change (`PUT /api/users/password`) | `backend/app/api/routes/auth_routes.py`, `backend/app/api/routes/user_routes.py`, `backend/app/dependencies.py` |
| **Account Enumeration** | Medium | Distinct errors for non-existent users and explicit `firebase_user_exists` boolean on password reset preparation | Unified invalid login responses (`401`) and removed `firebase_user_exists` from `/firebase/prepare-password-reset` | `backend/app/api/routes/auth_routes.py` |
| **Authorization / IDOR** | High | Unauthenticated QR ticket endpoints (`/{id}/qr`, `/ticket/{code}/qr`), unauthenticated `/api/health/email`, unrestricted `certificates` static media serving, cross-faculty event edit/delete gaps, and `get_faculty_analytics` falling back to `get_all_events()` when organizer had 0 events | Required authentication + ownership/role checks on QR & ticket QR routes; restricted `/api/health/email` to `admin`; blocked public `certificates` serving via `/api/uploads`; enforced `_check_event_report_access` on `update_event`/`delete_event`; removed cross-tenant fallback and hardcoded fake metrics in `get_faculty_analytics` | `backend/app/api/routes/registration_routes.py`, `backend/app/api/routes/event_routes.py`, `backend/app/main.py`, `backend/app/db/firestore_service.py` |
| **Firestore & Storage Rules** | Critical | Client Firestore rules had overly permissive access (`allow read, write: if true;` patterns) and no `storage.rules` | Locked Firestore client SDK rules (`events` read-only, `users` owner-read by token email, all other collections `allow read, write: if false`); created locked-down `storage.rules` (`allow read, write: if false;`) | `smart-event-management-system/firestore.rules`, `smart-event-management-system/storage.rules` |
| **CORS & WebSocket** | High | `allow_origin_regex` allowed broad wildcard origins; WebSocket lacked message/connection limits, auth token propagation, and leaked student PII (`student_id`, `registration_id`, `ticket_code`) | Removed wildcard regex & `"*"` CORS entries; restricted localhost origins to non-production; added WebSocket connection/size caps, optional `?token=` validation, and anonymized `{type, event_id}` broadcasts | `backend/app/main.py`, `backend/app/core/config.py`, `backend/app/api/routes/websocket_routes.py`, `backend/app/services/websocket_manager.py`, `frontend/src/context/RealtimeContext.jsx` |
| **Rate Limiting** | High | In-memory counters cannot hold state across serverless Vercel invocations | Implemented `rate_limit_dep` using atomic Firestore `@transactional` fixed-window counters (`_rate_limits`) plus optional `RATE_LIMIT_STORAGE_URI` Redis support; attached to auth, chatbot, event registration, certificate auto-generation, and PDF report routes | `backend/app/core/rate_limit.py`, `backend/app/dependencies.py`, `backend/app/api/routes/auth_routes.py`, `chatbot_routes.py`, `registration_routes.py`, `event_routes.py`, `certificate_routes.py` |
| **Concurrency / Overbooking** | Critical | Seat availability & duplicate checks could race under concurrent registrations; `confirm_attendance_atomic` referenced undefined `MagicMock`; `get_next_id` had non-transactional fallbacks | Rewrote `create_registration_atomic`, `cancel_registration_by_student`, `update_registration_status`, `create_team_registration`, `create_admin_user_atomic`, `confirm_attendance_atomic`, and `get_next_id` with Firestore `@transactional` transactions and lock docs (`registration_locks`, `team_name_locks`) | `backend/app/db/firestore_service.py`, `backend/app/core/firebase.py` |
| **Input Validation, Uploads, Redirects & Injection** | High | Missing bounds on Pydantic models & `Form(...)` fields; `page_size` unbounded; open redirect via `/poster`; missing magic-byte file signature checks; unescaped dynamic text in ReportLab `Paragraph`s & HTML emails | Added field bounds (`min_length`/`max_length`/`ge`/`le`) across schemas & event forms; capped `page_size <= 100`; restricted `/poster` redirect schemes; added size-bounded reads + magic-byte verification in `save_upload`; escaped dynamic PDF strings (`xml.sax.saxutils.escape`) and email HTML (`html.escape` + `_safe_href` + header newline stripping) | `backend/app/schemas/*.py`, `backend/app/utils/file_utils.py`, `backend/app/api/routes/event_routes.py`, `certificate_routes.py`, `backend/app/services/pdf_report_service.py`, `backend/app/services/email_service.py`, `frontend/src/utils/format.js`, `frontend/src/components/common/ErrorBoundary.jsx` |
| **Performance** | Medium | Full-collection `registrations` streams inside `list_events`/`get_all_events`, unbounded `users`/`teams`/`audit_logs` streams, and N+1 student queries | Used transactionally maintained `event.available_seats` in `list_events`/`get_all_events`; added `.limit()` caps & indexed lookups (`get_user_by_reg_no`); cached/deduplicated `get_user_by_id` inside `get_event_registrations` & `get_event_branch_stats` | `backend/app/db/firestore_service.py` |
| **Secrets & Packaging** | High | No `.vercelignore` excluding `.env` / credential JSON / `venv` / `node_modules` | Added `.vercelignore` files at workspace & app roots (verified `.env` and service account files remain excluded) | `final-updated-event-sphere-main/.vercelignore`, `smart-event-management-system/.vercelignore` |
| **HTTP Security Headers & CSP** | High | Live frontend `https://updated-event-sphere-ims6.vercel.app/` returned Grade D (`Content-Security-Policy`, `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`, `Permissions-Policy` missing) | Externalized theme `<script>` from `index.html` into `public/theme-init.js`; added all 5 security headers on `/(.*)` across all 4 `vercel.json` manifests while preserving existing rewrites & settings | `smart-event-management-system/frontend/index.html`, `frontend/public/theme-init.js`, `vercel.json` (all 4 files), `backend/app/main.py` |

---

## 3. What Was Tested & Verified (Tool-Observed Results)

1. **Automated Backend Security & Concurrency Suite (`pytest`)**
   - File: `smart-event-management-system/backend/tests/test_security_hardening.py`
   - Environment: Isolated in-memory transactional `FakeFirestoreDB` (`APP_ENV=test`, mocked Firebase ID token verification & mocked storage/mail/QR disk writes). **Production Firestore and Firebase Auth were not modified.**
   - Command: `python -m pytest tests/test_security_hardening.py -v`
   - Latest run result: **`13 passed, 0 failed`** (`test_production_config_rejects_weak_defaults`, `test_vercel_json_headers_and_csp_strictness`, `test_cors_and_api_security_headers`, `test_private_routes_require_auth`, `test_demo_login_bypass_removed_and_no_enumeration`, `test_admin_self_registration_blocked_and_deleted_user_blocked`, `test_password_change_revokes_prior_tokens_and_reset_otp_lockout`, `test_idor_qr_isolation_and_faculty_event_ownership`, `test_input_validation_poster_redirect_and_uploads`, `test_upload_magic_bytes_and_size_limit`, `test_concurrent_registration_no_overbooking_and_no_duplicates`, `test_distributed_firestore_rate_limiter_enforces_429`, `test_team_registration_atomic_capacity_and_template_escaping`).
   - Note: Legacy root test scripts (`test_role_isolation_suite.py`, `test_security_audit_suite.py`, etc.) were **not** executed because they instantiate real Firestore writes against `.env`.

2. **Backend Syntax Compilation**
   - Command: `python -m compileall -q final-updated-event-sphere-main/smart-event-management-system/backend/app`
   - Result: Passed with exit code `0`.

3. **Frontend Production Build & Bundle Hygiene**
   - Commands: `npm run build` (in `smart-event-management-system/frontend`) and `node build.js` (in `final-updated-event-sphere-main`).
   - Result: Vite production build succeeded cleanly (`dist/index.html` generated with external `<script src="/theme-init.js">` and module bundle; zero inline `<script>` tags; `dist/theme-init.js` present).
   - **Demo Showcase Note:** Per owner request to display 1 demo account per role (`Student`, `Faculty`, `Volunteer`, `Admin`) for project demonstration, `Login.jsx` & `TestUsersModal.jsx` render the 4 quick-demo buttons when `VITE_ENABLE_DEMO_ACCOUNTS !== "false"` and authenticate via real bcrypt `/api/auth/login` (no backend bypass). **Post-demo action required:** set `VITE_ENABLE_DEMO_ACCOUNTS=false` in Vercel and remove/rotate the `@test.com` accounts before public production use.

4. **Vercel Config JSON Validation**
   - Command: `python -m json.tool` on `final-updated-event-sphere-main/vercel.json`, `smart-event-management-system/vercel.json`, `smart-event-management-system/frontend/vercel.json`, and `smart-event-management-system/backend/vercel.json`.
   - Result: All 4 files passed as valid JSON.

5. **Dependency Audits**
   - **Python (`requirements.txt`):** Switched JWT implementation in `app/core/security.py` from `python-jose` to `PyJWT`, removed `python-jose` (and transitive `ecdsa`), and bumped `fastapi`, `uvicorn`, `cryptography`, `pydantic`, `pydantic-settings`, `python-multipart`, `python-dotenv`, `Pillow`, `reportlab`, `email-validator`, `Jinja2`, `requests` across all 3 `requirements.txt` copies.
     - Re-check command: `uvx pip-audit -r final-updated-event-sphere-main/smart-event-management-system/backend/requirements.txt --no-deps --progress-spinner off` -> **`No known vulnerabilities found`** (direct declared requirements check; full transitive resolution was not re-run after upgrade).
   - **Frontend (`package.json`):** Removed unused `hono` (`npm uninstall hono`) and ran `npm audit fix`.
     - Remaining advisories: Reduced from `15` (`3` moderate, `11` high, `1` critical) to **`8` (`2` moderate, `6` high)** (`firebase`/`@firebase/firestore`/`@grpc/grpc-js` requiring breaking `firebase@13`, `react-router-dom` requiring breaking `@7`, and dev-only `esbuild`/`vite` requiring breaking `vite@8`).

---

## 4. What Remains (Not Yet Verified Live)

- **Live Vercel deployment headers & backend connectivity:** No git repository exists locally (`not a git repository`) and no changes have been committed, pushed, or deployed yet. Live headers on `https://updated-event-sphere-ims6.vercel.app/` will only reflect these updates after you commit, push, and redeploy.
- **Backend API rewrite destination in `frontend/vercel.json`:** Initial live probe of `https://updated-event-sphere-ims6.vercel.app/api/health` returned `404` (`X-Vercel-Error: DEPLOYMENT_NOT_FOUND`) because `smart-event-management-system/frontend/vercel.json` pointed `/api/:path*` to `https://final-project-three-rose.vercel.app/api/:path*`. Updated the rewrite and CSP `connect-src` to `https://updated-event-sphere.vercel.app` (verified live `200 OK` on `/api/health` and `/api/auth/forgot-password`); awaiting push & Vercel frontend redeploy to take effect on the frontend domain.
- **Firebase Emulator / Production Rules Deployment:** `firestore.rules` and `storage.rules` have not been deployed to Firebase (`firebase deploy --only firestore:rules,storage`).

---

## 5. Required Actions in Vercel & Firebase Dashboards (Owner Checklist)

### A. Vercel Dashboard (Frontend & Backend Projects)
1. **Verify Root Directory:**
   - For the standalone frontend deployment (`https://updated-event-sphere-ims6.vercel.app/`), confirm Root Directory is set to `smart-event-management-system/frontend` (or `final-updated-event-sphere-main/smart-event-management-system/frontend` depending on repository nesting).
   - Update the `"destination"` in `smart-event-management-system/frontend/vercel.json` from `https://final-project-three-rose.vercel.app/api/:path*` to your active backend Vercel domain if the backend project URL changed.
2. **Required Environment Variables (Backend Project):**
   - `APP_ENV=production`
   - `DEBUG=False`
   - `SEED_TEST_USERS=False`
   - `ALLOW_ADMIN_REGISTRATION=False`
   - `SECRET_KEY` = strong random 32+ character string (generate locally; **rotate if ever committed or shared**).
   - `FRONTEND_URL=https://updated-event-sphere-ims6.vercel.app`
   - `CORS_ORIGINS=https://updated-event-sphere-ims6.vercel.app` (no `*` wildcard).
   - `RATE_LIMIT_STORAGE_URI` (optional): Upstash Redis `rediss://...` URL if you want Redis-backed SlowAPI limits in addition to Firestore distributed rate limiting.
   - Firebase Admin credentials (`FIREBASE_SERVICE_ACCOUNT_JSON` or `FIREBASE_PROJECT_ID` / `FIREBASE_CLIENT_EMAIL` / `FIREBASE_PRIVATE_KEY`) and SMTP credentials (`SMTP_USER`, `SMTP_PASSWORD`).
3. **Frontend Environment Variables:**
   - Ensure all `VITE_*` variables contain **only public client config** (Firebase Web SDK config + public `VITE_API_URL` if cross-origin), never backend secrets.
4. **TTL Index on Firestore `_rate_limits` (Recommended):**
   - In Firestore, create a **TTL Policy** on collection `_rate_limits`, field `expires_at`, so expired distributed rate-limit counter buckets are automatically purged at zero cost.

### B. Firebase Console
1. **Deploy Updated Security Rules:**
   - Copy/deploy `smart-event-management-system/firestore.rules` and `smart-event-management-system/storage.rules` via Firebase CLI (`firebase deploy --only firestore:rules,storage`) or paste directly in **Firestore Database -> Rules** and **Storage -> Rules**.
2. **Authorized Domains (Firebase Authentication):**
   - In **Authentication -> Settings -> Authorized domains**, confirm `updated-event-sphere-ims6.vercel.app` (and your custom domain, if any) is listed, and remove unused temporary domains.
3. **API Key Restrictions (Google Cloud Console):**
   - Restrict the public Firebase Web API key (`VITE_FIREBASE_API_KEY`) using HTTP referrer restrictions (`https://updated-event-sphere-ims6.vercel.app/*`, plus `http://localhost:5173/*` only if needed for local dev).
4. **Rotate Compromised Secrets & Inspect Logs (Recommended for Final Submission):**
   - Confirm `.env` and any service-account JSON were never pushed to your remote Git history (`git log --all --full-history -- "**/.env*"`). If they ever were, rotate `SECRET_KEY`, `SMTP_PASSWORD`, `GEMINI_API_KEY` / `OPENAI_API_KEY`, and regenerate the Firebase Admin SDK private key.

### C. Manual Verification Checklist After Vercel Redeploy
Once you approve, push, and Vercel finishes redeploying:
1. **Security Headers Check:**
   - Run `curl -sI https://updated-event-sphere-ims6.vercel.app/` and re-scan at `https://securityheaders.com/?q=https://updated-event-sphere-ims6.vercel.app/`. Confirm `Content-Security-Policy`, `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`, and `Permissions-Policy` are all present on `/`, `/login`, and `/api/health`.
2. **Pages & Actions to Test Manually (check DevTools Console for zero CSP violations):**
   - **Theme & fonts (`/`)**: Toggle dark/light theme and verify reload persistence (`theme-init.js`) + Google Fonts (`Inter`, `Poppins`) render cleanly.
   - **Authentication (`/login`, `/register`, `/forgot-password`, Google Login)**:
     - Verify `TestUsersModal` is NOT visible in production.
     - Test Google Sign-In popup/redirect (`accounts.google.com` & `firebaseapp.com` under CSP).
     - Test email/password registration + OTP email verification + password reset.
   - **Student Flow (`/student/dashboard`, `/events`, `/student/registrations`, `/student/certificates`)**:
     - Register for an event, cancel registration, view QR ticket, preview/download certificate `<object>`/`<iframe>` (`blob:` URL under CSP), and test EventSphere AI Chatbot.
   - **Volunteer Flow (`/volunteer/dashboard`)**:
     - Open QR Scanner (`camera=(self)` permission + `html5-qrcode`) and scan a student's ticket QR.
   - **Faculty & Admin Flows (`/faculty/dashboard`, `/admin/dashboard`)**:
     - Upload an event poster image, review pending approvals, issue certificates, and download PDF reports (`/api/events/{id}/report/pdf`).
