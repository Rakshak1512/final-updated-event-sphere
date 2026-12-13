<div align="center">

# EventSphere

### Smart Event Management System for Campuses

Role-based event management with QR check-in, auto-generated certificates, live updates and an AI assistant.

**React 18 · Vite · FastAPI · Firebase Firestore · Vercel**

[Live App](https://updated-event-sphere-ims6.vercel.app) · [Backend API](https://updated-event-sphere.vercel.app/api/health) · [Workflow](#-complete-project-workflow) · [Getting Started](#-getting-started)

</div>

---

## 📖 About

**EventSphere** is a full-stack web platform that runs a college event from start to finish: sign-up and approvals, event creation, student registration (solo or team), QR-code tickets, gate check-in, results, certificates, feedback and analytics.

It has four role-based portals (**Admin / Principal, Faculty, Student, Volunteer**). Every account is verified by email OTP and approved by the next role up before it can be used.

---

## 🗺️ Complete Project Workflow

![EventSphere Complete Project Workflow](https://raw.githubusercontent.com/Rakshak1512/final-updated-event-sphere/main/EventSphere_%20project_Complete_Workflow.png)

The nine stages are: **Sign up → Approval → Login → Event setup → Registration → Entry + ticket → Event day → Results → Reports.**

| Role | What they do |
|---|---|
| 🟣 **Admin (Principal)** | Approves faculty, optionally assigns tasks to faculty, views analytics and PDF reports |
| 🟢 **Faculty** | Signs up, approves students and volunteers, creates events, reviews registrations, declares results, generates certificates, exports event reports |
| 🔵 **Student** | Signs up, finds and registers for events (solo or team), gets a QR ticket, downloads certificates, gives feedback |
| 🟠 **Volunteer** | Signs up, scans QR tickets at the gate (verify, then confirm attendance) |

---

## ✨ Features

**Accounts and security**
- Email + password login, or **email OTP login** (6-digit OTP sent through Gmail SMTP)
- **JWT** access and refresh tokens, with session revocation on logout
- **Role guard** sends each user to `/admin`, `/faculty`, `/student` or `/volunteer`
- Approval chain: faculty are approved by the admin, students and volunteers by faculty
- Only one admin account can exist; self-signup as admin is blocked once it is taken
- Passwords hashed with bcrypt, API rate limiting (slowapi), CORS allow-list

**Events and registration**
- Event creation with title, venue, date, time, seats, category and poster (poster designer included)
- Search and browse events, plus a database-grounded **AI chatbot** (Google Gemini or OpenAI)
- **Solo or team** registration (configurable maximum team size)
- Seat counts change in **atomic Firestore transactions**, so events cannot be overbooked
- Faculty approve or reject each registration, and the student is emailed

**Event day**
- **QR ticket** and registration slip (PDF) for each registration
- Volunteer check-in has **two steps (verify, then confirm)** and blocks duplicate check-ins
- Live **WebSocket** push for registrations and check-ins

**After the event**
- Declare winners (results), then **auto-generate certificate PDFs** that are emailed to students
- Students download their own certificates and submit event **feedback / ratings**
- Role-specific analytics dashboards (Chart.js) and **PDF reports** (event reports, faculty / student / volunteer approval lists)
- In-app notifications, global search, light / dark theme, installable PWA manifest

---

## 🧱 Tech Stack

| Layer | Technology |
|---|---|
| **Frontend** | React 18, Vite, React Router, Axios, Context API, Framer Motion, Chart.js, react-hot-toast, html5-qrcode, jsPDF, pdf-lib |
| **Backend** | Python 3.12, FastAPI, Uvicorn, Pydantic v2, python-jose (JWT), passlib + bcrypt, slowapi, Mangum |
| **Database** | Firebase Firestore (NoSQL) via the Firebase Admin SDK |
| **Services** | Gmail SMTP (OTP and alerts), ReportLab (PDF), `qrcode` + Pillow (QR), WebSockets, Gemini / OpenAI chatbot |
| **Hosting / CI** | Vercel (frontend and FastAPI serverless function), GitHub Actions |

### Architecture

```
React 18 + Vite  ──►  FastAPI (JWT + role guards)  ──►  Services  ──►  Firestore
4 role portals        17 routers, /api/*                Gmail OTP,       users, events,
Router, Axios, auth                                     PDF, QR,         registrations, results,
                                                        WebSocket,       certificates, feedback…
                                                        AI chatbot
```

Posters and QR images are stored in `uploads/`; certificate PDFs are also stored in Firestore. On Vercel the upload folder is `/tmp/uploads` and files are restored from Firebase Storage when available.

---

## 📁 Project Structure

```
.
├── api/index.py                      # Vercel serverless entry point (FastAPI + Mangum)
├── build.js                          # Builds the frontend for Vercel
├── vercel.json                       # Rewrites /api/* to the FastAPI function, SPA fallback
├── requirements.txt                  # Python dependencies used by the Vercel function
├── .github/workflows/ci.yml          # CI: frontend build + backend compile check
├── EventSphere_ project_Complete_Workflow.png   # Workflow diagram used in this README
└── smart-event-management-system/
    ├── backend/
    │   ├── app/
    │   │   ├── main.py               # FastAPI app, CORS, media server, router registration
    │   │   ├── dependencies.py       # get_current_user / role guards
    │   │   ├── core/                 # config, security (JWT, bcrypt), Firebase init
    │   │   ├── api/routes/           # auth, users, events, registrations, volunteer, results,
    │   │   │                         # certificates, feedback, notifications, analytics, admin,
    │   │   │                         # chatbot, search, websocket
    │   │   ├── models/               # User, Event, Registration, Team, Result, Certificate, …
    │   │   ├── schemas/              # Pydantic request / response schemas
    │   │   ├── db/firestore_service.py   # Firestore queries and transactions
    │   │   ├── services/             # email, PDF reports, chatbot, WebSocket manager, storage, seeding
    │   │   └── utils/                # QR, PDF, file and email helpers
    │   ├── run_server.py             # Local dev launcher (port handling)
    │   ├── test_*.py                 # Test and audit suites
    │   └── .env.example
    ├── frontend/
    │   ├── src/
    │   │   ├── pages/                # landing, auth, admin, faculty, student, volunteer, shared
    │   │   ├── components/           # layout, charts, certificate, chatbot, common, ui
    │   │   ├── context/              # Auth, Theme, Realtime (WebSocket)
    │   │   ├── api/                  # Axios instance (token refresh) and service layer
    │   │   └── utils/                # PDF / export helpers
    │   ├── vite.config.js            # Dev server on :5173, proxies /api and /uploads
    │   └── .env.example
    ├── database/firebase_schema.md   # Firestore collections reference
    └── firestore.rules               # Firestore security rules
```

---

## 🚀 Getting Started

### Prerequisites

- **Node.js 20** and npm
- **Python 3.12**
- A **Firebase project** with Firestore enabled (or the Firestore emulator)
- A Gmail account with an [App Password](https://myaccount.google.com/apppasswords) for sending OTP emails
- Optional: a Gemini or OpenAI API key for the chatbot

### 1. Clone the repository

```bash
git clone https://github.com/Rakshak1512/final-updated-event-sphere.git
cd final-updated-event-sphere/smart-event-management-system
```

### 2. Firebase setup

1. In the [Firebase Console](https://console.firebase.google.com/), create a project and enable **Cloud Firestore**.
2. Go to **Project settings → Service accounts → Generate new private key**.
3. Use **one** of these in `backend/.env`:
   - **Key file:** save it as `backend/firebase_credentials.json` and set `FIREBASE_CREDENTIALS_PATH=./firebase_credentials.json`
   - **Env vars:** set `FIREBASE_PROJECT_ID`, `FIREBASE_CLIENT_EMAIL`, `FIREBASE_PRIVATE_KEY`
   - **Emulator:** set `FIRESTORE_EMULATOR_HOST=localhost:8080`
4. Deploy the security rules (optional but recommended):
   ```bash
   firebase deploy --only firestore:rules
   ```

### 3. Backend

```bash
cd backend
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env              # then fill in the values (see table below)

uvicorn app.main:app --reload --port 8000
# or: python run_server.py
```

- API: http://localhost:8000/api
- Swagger docs: http://localhost:8000/docs
- Health check: http://localhost:8000/api/health

### 4. Frontend

```bash
cd frontend
npm install
cp .env.example .env              # VITE_API_URL=http://127.0.0.1:8000
npm run dev
```

App: http://localhost:5173 (Vite proxies `/api`, `/uploads` and the WebSocket to the backend).

### 5. Production build

```bash
cd frontend
npm run build
npm run preview
```

---

## 🔐 Environment Variables

Copy `backend/.env.example` to `backend/.env`. **Never commit real secrets.** `.env` and Firebase key files are already in `.gitignore`.

| Variable | Purpose |
|---|---|
| `SECRET_KEY` | JWT signing secret. **Use a long random value in production** |
| `ACCESS_TOKEN_EXPIRE_MINUTES` / `REFRESH_TOKEN_EXPIRE_DAYS` | Token lifetimes (default 60 min / 7 days) |
| `FRONTEND_URL`, `BACKEND_URL`, `CORS_ORIGINS` | URLs and allowed origins |
| `FIREBASE_CREDENTIALS_PATH` or `FIREBASE_PROJECT_ID` + `FIREBASE_CLIENT_EMAIL` + `FIREBASE_PRIVATE_KEY` | Firestore access |
| `FIREBASE_STORAGE_BUCKET` | Optional: restores uploaded files on serverless hosting |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM_NAME`, `SMTP_FROM_EMAIL`, `SMTP_USE_TLS` | Gmail SMTP for OTP and notification emails |
| `ENABLE_EMAIL_NOTIFICATIONS_FOR_OTHER_THINGS` | Turn on non-authentication emails |
| `AI_PROVIDER`, `AI_MODEL`, `GEMINI_API_KEY`, `OPENAI_API_KEY` | AI chatbot (it falls back to database answers without a key) |
| `OTP_EXPIRE_MINUTES`, `OTP_LENGTH`, `OTP_RESEND_COOLDOWN_SECONDS`, `OTP_MAX_ATTEMPTS` | OTP rules |
| `MAX_UPLOAD_SIZE_MB`, `UPLOAD_DIR` | Upload limits and folder |
| `RATE_LIMIT_PER_MINUTE` | API rate limit |
| `SEED_TEST_USERS` | `true` creates demo accounts at startup (leave `false` in production) |

Frontend (`frontend/.env`): `VITE_API_URL`, plus optional `VITE_FIREBASE_*` keys for the Firebase client SDK.

### Demo accounts

With `SEED_TEST_USERS=true`, the backend creates one demo user per role: `student@test.com`, `faculty@test.com`, `volunteer@test.com` and `admin@test.com`. Their passwords are defined in `backend/app/services/seed_service.py`. **Remove or change them before real use.**

---

## 🔌 API Overview

All endpoints live under `/api`. Interactive docs are at `/docs` when the backend is running.

| Area | Base path | Highlights |
|---|---|---|
| Auth | `/api/auth` | register, verify email, login, email OTP login, refresh, logout, forgot / reset password |
| Users | `/api/users` | profile, picture, email, password, notification preferences |
| Events | `/api/events` | list, create, update, delete, capacity, poster, event report (JSON and PDF) |
| Registrations | `/api/registrations` | register, team registration, QR, slip PDF, approve / reject, branch stats |
| Volunteer | `/api/volunteer` | dashboard, `verify-ticket`, `confirm-attendance` |
| Results | `/api/results` | declare, update and delete winners per event |
| Certificates | `/api/certificates` | auto-generate, upload, download, my certificates |
| Feedback | `/api/feedback` | submit feedback, event and faculty summaries |
| Admin | `/api/admin`, `/api/faculty` | faculty approvals, task assignments, summary and approval-list PDF reports |
| Analytics | `/api/analytics` | student, faculty and admin dashboards |
| Others | `/api/notifications`, `/api/chatbot`, `/api/search`, `/api/ws` | notifications, AI assistant, global search, live WebSocket |

---

## 🗄️ Database

Firestore collections include `users`, `events`, `registrations`, `teams`, `event_results`, `certificates`, `feedbacks`, `notifications`, `assignments`, `volunteer_scans`, `event_edit_history`, `audit_logs` and the OTP / verification collections (`login_otps`, `email_verifications`, `password_resets`, `pending_registrations`). See [`smart-event-management-system/database/firebase_schema.md`](smart-event-management-system/database/firebase_schema.md) for the field-level reference and [`firestore.rules`](smart-event-management-system/firestore.rules) for the access rules.

---

## ☁️ Deployment (Vercel)

The repository root is deployed as a single Vercel project:

- `build.js` builds the React app into `smart-event-management-system/frontend/dist`
- `api/index.py` exposes the FastAPI app as a serverless function (30 s max duration)
- `vercel.json` rewrites `/api/*` and `/uploads/*` to the function and everything else to `index.html`

Set the environment variables from the table above in the Vercel project settings.

**CI** (`.github/workflows/ci.yml`) runs on every push and pull request to `main`: frontend `npm run build`, and backend `pip install` plus `python -m compileall app`.

**Live deployments**

| | URL |
|---|---|
| Frontend | https://updated-event-sphere-ims6.vercel.app |
| Backend API | https://updated-event-sphere.vercel.app |

---

## 🧪 Testing

The backend ships with test and audit suites in `smart-event-management-system/backend/` (role isolation, OTP security lifecycle, security audit, capacity and realtime, chatbot, global search, Firestore end-to-end and more). They talk to a real Firestore, so configure `backend/.env` with a **test** Firebase project (or the emulator) first:

```bash
cd smart-event-management-system/backend
python -m unittest test_role_isolation_suite.py -v
```

---

## 🛡️ Key Rules Enforced in the Code

- Only one admin exists; self-signup as admin is blocked
- Faculty need admin approval; students and volunteers need faculty approval
- Seat counts change in atomic transactions, so there is no overbooking
- Check-in has two steps (verify, confirm) and blocks duplicates
- One certificate per student per event; the PDF is emailed
- Registrations and check-ins push live WebSocket updates

---

## 🤝 Contributing

1. Fork the repository and create a branch: `git checkout -b feature/my-feature`
2. Commit your changes and push the branch
3. Open a pull request against `main`

---

## 👨‍💻 Author

**Rakshak S** — 3rd-year BCA, MLA Academy of Higher Learning, Bengaluru

GitHub: [@Rakshak1512](https://github.com/Rakshak1512)

> Built as a final-year BCA project.
