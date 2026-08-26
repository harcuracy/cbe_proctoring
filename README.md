# AI Exam Proctoring System

An AI-powered online examination and proctoring platform built using **FastAPI, React, PostgreSQL, OpenCV, MediaPipe, and YOLOv8**.

The system allows students to take online examinations while AI-based proctoring monitors suspicious activities such as multiple faces, looking away, abnormal head movement, and other suspicious behaviour.

Administrators can manage users, exams, and questions, review AI-generated suspicious activity reports, monitor student performance, and analyze individual examination attempts.

---

## Live Demo

### Frontend

https://ai-exam-proctoring-system-ruddy.vercel.app

### Backend API

https://ai-exam-proctoring-backend.onrender.com

### Swagger API Documentation

https://ai-exam-proctoring-backend.onrender.com/docs

### Source Code

https://github.com/Boddusai/AI-Exam-Proctoring-System

---

## Deployment

The application is deployed using:

- **Frontend:** Vercel
- **Backend:** Render
- **Database:** Neon PostgreSQL
- **Source Code:** GitHub

The frontend communicates with the deployed FastAPI backend using environment-based API configuration.

Production WebSocket connections automatically use `wss://` when the backend is served over HTTPS.

---

## Features

### Student Features

- Student registration and login
- JWT-based authentication
- Role-based access control
- View available exams
- Select and start an exam
- Timed online examination
- Multiple-choice question answering
- Automatic exam submission
- Exam result display
- Exam history
- Browser-based camera monitoring
- AI-powered live proctoring
- Suspicious activity monitoring during exams

### AI Proctoring Features

- Face detection
- Multiple-face detection
- Eye movement monitoring
- Look-away detection
- Head pose detection
- Looking left detection
- Looking right detection
- Looking down detection
- Suspicious activity scoring
- AI event logging
- Browser camera frame analysis
- Real-time proctoring status
- WebSocket communication
- Suspicious event reporting
- Exam-attempt event association
- Risk-level analysis

### Admin Features

- Admin dashboard
- User management
- Secure admin account creation
- Exam management
- Question management
- AI reports dashboard
- Student performance dashboard
- Advanced analytics
- Attempt details
- Suspicious activity timeline
- Student rankings
- Risk analysis
- AI event history
- CSV report export
- PDF report generation

---

## AI Proctoring Flow

The deployed application processes camera frames using the following workflow:

```text
Student Camera
      ↓
React Frontend
      ↓
Browser Captures Camera Frame
      ↓
POST /proctor/analyze-frame
      ↓
FastAPI Backend
      ↓
OpenCV + MediaPipe
      ↓
Face / Eye / Head Detection
      ↓
Suspicious Activity Score
      ↓
AI Event Stored in PostgreSQL
      ↓
Admin Reports and Analytics
```

Camera frames are periodically captured by the React frontend and sent to the FastAPI backend for AI analysis.

This architecture allows the deployed backend to analyze the student's browser camera instead of trying to access a webcam attached directly to the cloud server.

---

## AI Detection Available in Production

The currently deployed version supports:

- Face detection
- Multiple-face detection
- Eye/look-away detection
- Head pose detection
- Looking left detection
- Looking right detection
- Looking down detection
- Suspicious activity scoring
- AI event persistence
- Risk analysis
- Attempt-based AI event tracking
- Admin event reporting

These features have been tested successfully in the deployed application.

---

## YOLO Phone Detection

YOLOv8-based mobile phone detection is included in the project source code.

However, mobile phone detection is currently disabled on the **Render Free** deployment because loading **YOLO, PyTorch, MediaPipe, and OpenCV** together requires more memory than the 512 MB free instance can reliably provide.

Phone detection can be enabled on a higher-memory deployment using:

```env
ENABLE_PHONE_DETECTION=true
```

For the current Render Free deployment:

```env
ENABLE_PHONE_DETECTION=false
```

The YOLO model file is included in the backend project as:

```text
backend/yolov8n.pt
```

---

## Technology Stack

### Frontend

- React
- Vite
- Material UI
- Axios
- React Router
- Recharts
- jsPDF
- HTML5 MediaDevices API

### Backend

- Python
- FastAPI
- SQLAlchemy
- Pydantic
- JWT Authentication
- WebSockets
- Uvicorn

### Database

- PostgreSQL
- Neon PostgreSQL

### AI / Computer Vision

- OpenCV
- MediaPipe
- YOLOv8
- Ultralytics
- TensorFlow Lite

### Deployment

- Vercel
- Render
- Neon PostgreSQL
- GitHub

---

## Project Structure

```text
AI-Exam-Proctoring-System/
│
├── backend/
│   ├── app/
│   │   ├── ai/
│   │   │   ├── audio_detector.py
│   │   │   ├── eye_tracker.py
│   │   │   ├── face_detector.py
│   │   │   ├── head_pose.py
│   │   │   ├── object_detector.py
│   │   │   ├── proctor_engine.py
│   │   │   ├── suspicious_score.py
│   │   │   └── websocket_manager.py
│   │   │
│   │   ├── auth/
│   │   ├── database/
│   │   ├── models/
│   │   ├── routers/
│   │   ├── schemas/
│   │   ├── services/
│   │   └── utils/
│   │
│   ├── .env.example
│   ├── requirements.txt
│   ├── create_tables.py
│   └── yolov8n.pt
│
├── frontend/
│   ├── public/
│   ├── src/
│   │   ├── assets/
│   │   ├── components/
│   │   ├── pages/
│   │   │   ├── admin/
│   │   │   ├── auth/
│   │   │   └── student/
│   │   ├── routes/
│   │   ├── services/
│   │   └── utils/
│   │
│   ├── .env.example
│   ├── package.json
│   ├── vite.config.js
│   └── vercel.json
│
├── .gitignore
└── README.md
```

---

## Installation

### 1. Clone the Repository

```bash
git clone https://github.com/Boddusai/AI-Exam-Proctoring-System.git
```

Move into the project:

```bash
cd AI-Exam-Proctoring-System
```

---

## Backend Setup

Move into the backend directory:

```bash
cd backend
```

Create a Python virtual environment:

```bash
python -m venv venv
```

Activate it on Windows:

```bash
venv\Scripts\activate
```

Install backend dependencies:

```bash
pip install -r requirements.txt
```

Create a `.env` file based on:

```text
backend/.env.example
```

Example:

```env
DATABASE_URL=your_postgresql_database_url
SECRET_KEY=your_secret_key
ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=30
CORS_ORIGINS=http://localhost:5173
ENABLE_PHONE_DETECTION=false
```

Start the FastAPI development server:

```bash
uvicorn app.main:app --reload
```

Backend URL:

```text
http://127.0.0.1:8000
```

Swagger API documentation:

```text
http://127.0.0.1:8000/docs
```

---

## Frontend Setup

Open another terminal and move into the frontend directory:

```bash
cd frontend
```

Install frontend dependencies:

```bash
npm install
```

Create a `.env` file:

```env
VITE_API_URL=http://127.0.0.1:8000
```

Start the React development server:

```bash
npm run dev
```

Frontend URL:

```text
http://localhost:5173
```

---

## Authentication and Authorization

The application uses **JWT-based authentication** with role-based authorization.

Supported roles are:

```text
student
admin
```

### Student Registration

Public registration automatically creates a student account.

Users cannot register themselves as administrators through the public registration page.

### Admin Creation

An existing administrator can securely create another administrator account through the **User Management** page.

This prevents unauthorized users from assigning themselves the admin role.

---

## Student Workflow

```text
Register / Login
      ↓
Student Dashboard
      ↓
Choose Exam
      ↓
Start Exam Attempt
      ↓
Camera Permission
      ↓
AI Proctor Monitoring
      ↓
Answer Questions
      ↓
Submit Exam
      ↓
Result
      ↓
Exam History
```

---

## Admin Workflow

```text
Admin Login
      ↓
Admin Dashboard
      ↓
Manage Users
Manage Exams
Manage Questions
      ↓
AI Reports
      ↓
Student Performance
      ↓
Advanced Analytics
      ↓
Attempt Details
      ↓
AI Event Timeline
```

---

## Main Student Modules

- Student Dashboard
- Take Exam
- AI Proctor Monitoring
- Exam Result
- Exam History

---

## Main Admin Modules

- Admin Dashboard
- User Management
- Exam Management
- Question Management
- AI Reports
- Student Performance
- Advanced Analytics
- Attempt Details

---

## Exam Management

Administrators can:

- Create exams
- View exams
- Edit exams
- Delete exams
- Configure exam duration
- Manage exam subjects
- Associate questions with exams

---

## Question Management

Administrators can:

- Select an exam
- Create questions
- Add four answer choices
- Define the correct answer
- Edit existing questions
- Delete questions

Correct answers are not exposed through student-facing question APIs.

---

## AI Event Monitoring

Suspicious activities detected during an examination are stored as AI events.

Examples include:

- Multiple Faces Detected
- Looking Left
- Looking Right
- Looking Down
- Looking Away

Each suspicious event contributes points to the student's current suspicious activity score.

The accumulated points are used for:

- Risk analysis
- Suspicious activity summaries
- Attempt analytics
- Event timelines
- Administrator monitoring

---

## AI Event Persistence

Detected suspicious activities are associated with the corresponding exam attempt and stored in PostgreSQL.

Each stored event can include information such as:

```text
Attempt ID
Event Name
Suspicious Points
Timestamp
```

This allows administrators to review the AI activity of individual exam attempts after the examination has been submitted.

---

## Risk Analysis

AI events contribute suspicious points.

The analytics system uses accumulated suspicious points to classify examination behaviour into risk levels such as:

```text
Low
Medium
High
```

Risk information is displayed across:

- AI Reports
- Advanced Analytics
- Attempt Details
- Administrative dashboards

---

## Attempt Details

Administrators can inspect an individual examination attempt and view:

- Student information
- Exam information
- Exam score
- Total AI events
- Suspicious points
- Risk level
- High-risk events
- Medium-risk events
- Low-risk events
- Average event points
- Most common suspicious event
- Suspicious activity timeline
- Complete AI event history

---

## Student Performance Analytics

The Student Performance dashboard provides:

- Total students
- Total attempts
- Average score
- Highest score
- Student-wise average performance
- Pass/fail analysis
- Student rankings
- Performance details
- Leaderboard

---

## Advanced Analytics

The Advanced Analytics module provides:

- Total attempts
- High-risk attempts
- Medium-risk attempts
- Low-risk attempts
- Average suspicious points
- Risk distribution
- Exam-wise suspicious points
- Student-wise suspicious points
- Suspicious activity trends
- Top suspicious students
- Search and filtering
- Date filtering
- Pagination
- CSV export
- PDF export

---

## Reports

Administrators can generate and access:

- AI event reports
- Exam reports
- Student performance reports
- Suspicious activity analytics
- Attempt-level event timelines
- CSV exports
- PDF reports

---

## Real-Time Monitoring

The application uses WebSockets for real-time communication between the backend and frontend.

For local development:

```text
ws://127.0.0.1:8000
```

For HTTPS production deployments, the frontend automatically converts the backend URL to:

```text
wss://
```

---

## Browser Camera Processing

The camera is accessed directly through the student's browser using:

```javascript
navigator.mediaDevices.getUserMedia()
```

The frontend periodically captures a compressed camera frame and sends it to:

```text
POST /proctor/analyze-frame
```

The backend converts the uploaded JPEG image into an OpenCV frame and runs the AI detection pipeline.

This makes camera-based proctoring compatible with cloud deployment because the Render server does not need direct access to the student's physical webcam.

---

## Render Free Tier Optimization

The deployed backend runs on Render's free instance.

To reduce memory and CPU usage:

- Camera frames are resized before upload
- Frames are analyzed periodically instead of processing full video frame rate
- Heavy AI modules are lazy-loaded
- YOLO phone detection is disabled by default
- MediaPipe-based face, eye, and head monitoring remains enabled

This allows the core AI proctoring workflow to run within the limitations of the free deployment environment.

---

## Security

Sensitive configuration files are excluded from GitHub using `.gitignore`.

The following files and directories are not committed:

```text
backend/.env
frontend/.env
backend/venv/
backend/venv312/
frontend/node_modules/
frontend/dist/
frontend/.vercel/
```

Only safe example configuration files are included:

```text
backend/.env.example
frontend/.env.example
```

Database credentials and JWT secrets are stored using environment variables.

---

## Environment Variables

### Backend

```env
DATABASE_URL=your_postgresql_database_url
SECRET_KEY=your_secret_key
ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=30
CORS_ORIGINS=http://localhost:5173
ENABLE_PHONE_DETECTION=false
```

### Frontend

```env
VITE_API_URL=http://127.0.0.1:8000
```

For production, `VITE_API_URL` points to the deployed Render backend.

---

## Database

The project uses PostgreSQL hosted on Neon.

Major database entities include:

- Users
- Exams
- Questions
- Exam Attempts
- Student Answers
- AI Events

---

## Production Verification

The deployed application has been tested successfully for:

- Student registration
- Student login
- Admin login
- Role-based routing
- Secure admin creation
- User management
- Exam management
- Question management
- Exam selection
- Exam submission
- Result display
- Student history
- Browser camera access
- Camera frame upload
- Face detection
- Multiple-face detection
- Eye/look-away detection
- Head pose detection
- Suspicious score calculation
- AI event persistence
- Correct attempt-event association
- Neon PostgreSQL integration
- AI Reports
- Student Performance
- Advanced Analytics
- Attempt Details
- PDF report generation
- CSV export
- Vercel frontend deployment
- Render backend deployment

---

## Current Project Status

The core **AI Exam Proctoring System is complete and deployed**.

### Frontend

https://ai-exam-proctoring-system-ruddy.vercel.app

### Backend API

https://ai-exam-proctoring-backend.onrender.com

### Swagger Documentation

https://ai-exam-proctoring-backend.onrender.com/docs

### GitHub Repository

https://github.com/Boddusai/AI-Exam-Proctoring-System

---

## Known Deployment Limitation

YOLO-based phone detection is currently disabled on the Render Free deployment because of its limited memory.

All core MediaPipe-based proctoring features remain available in production.

Phone detection can be enabled when deploying the backend on a higher-memory server.

---

## Future Improvements

Possible future enhancements include:

- Higher-memory cloud deployment for YOLO phone detection
- Face identity verification
- Screen recording
- Voice activity detection
- Advanced cheating prediction models
- Email notifications
- Cloud storage for examination evidence
- More advanced administrator analytics
- Improved frontend code splitting
- Performance optimization
- Automated testing
- CI/CD improvements

---

## Author

**Boddu Sai Pavan**

GitHub:

https://github.com/Boddusai

---

## License

This project was developed for educational, learning, and portfolio purposes.