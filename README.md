# AI Exam Proctoring System

An AI-powered online examination and proctoring system built using FastAPI, React, PostgreSQL, OpenCV, MediaPipe, and YOLO.

The system allows students to take online examinations while AI-based proctoring monitors suspicious activities such as multiple faces, looking away, head movement, mobile phone detection, and other abnormal behavior.

Administrators can manage exams, questions, users, review AI-generated suspicious activity reports, monitor student performance, and analyze examination behavior.

---
## Live Demo

### Frontend
https://ai-exam-proctoring-system-ruddy.vercel.app

### Backend API
https://ai-exam-proctoring-backend.onrender.com

### Swagger API Documentation
https://ai-exam-proctoring-backend.onrender.com/docs

## Deployment

The application is deployed using:

- **Frontend:** Vercel
- **Backend:** Render
- **Database:** Neon PostgreSQL
- **Source Code:** GitHub

The frontend communicates with the deployed FastAPI backend using environment-based API configuration.

Production WebSocket connections automatically use `wss://` when the backend is served over HTTPS.

## Features

### Student Features

- Student registration and login
- JWT-based authentication
- Role-based access control
- View available exams
- Select and start an exam
- Timed online examination
- Answer multiple-choice questions
- Automatic exam submission
- Exam result display
- Exam history
- AI-based live proctoring

### AI Proctoring Features

- Face detection
- Multiple face detection
- Eye movement tracking
- Look-away detection
- Head pose detection
- Mobile phone detection using YOLO
- Suspicious activity scoring
- AI event logging
- Real-time WebSocket communication
- Live proctoring status
- Suspicious event reports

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
- CSV report export
- PDF report generation

---

## Technology Stack

### Frontend

- React
- Vite
- Material UI
- Axios
- Recharts
- jsPDF
- React Router

### Backend

- Python
- FastAPI
- SQLAlchemy
- Pydantic
- JWT Authentication
- WebSockets

### Database

- PostgreSQL
- Neon PostgreSQL

### AI / Computer Vision

- OpenCV
- MediaPipe
- YOLOv8
- TensorFlow Lite

---

## Project Structure

```text
AI-Exam-Proctoring-System/
│
├── backend/
│   ├── app/
│   │   ├── ai/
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
│   │   ├── routes/
│   │   ├── services/
│   │   └── utils/
│   │
│   ├── package.json
│   └── vite.config.js
│
├── .gitignore
└── README.md