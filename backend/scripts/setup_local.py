"""Create service-local secrets without printing them or changing existing values."""
from pathlib import Path
import secrets
from cryptography.fernet import Fernet

path = Path(__file__).resolve().parents[1] / ".env"
existing = path.read_text(encoding="utf-8") if path.exists() else ""
names = {line.split("=", 1)[0].strip() for line in existing.splitlines() if "=" in line and not line.lstrip().startswith("#")}
defaults = {
    "ENVIRONMENT": "development",
    "PROCTOR_API_KEY": secrets.token_urlsafe(48),
    "DATA_ENCRYPTION_KEYS": Fernet.generate_key().decode(),
    "DATABASE_URL": "sqlite:///./proctoring.db",
    "CORS_ORIGINS": "http://127.0.0.1:5173,http://localhost:5173",
    "ENABLE_PHONE_DETECTION": "true",
    "AUTO_TERMINATE": "false",
    "VLM_ENABLED": "false",
    "EXAM_GENERATION_ENABLED": "false",
    "DEMO_EXAMS_ENABLED": "false",
    "VLM_PROVIDER": "gemini",
    "VLM_MODEL": "gemini-3.8-flash",
    "GEMINI_API_KEY": "",
}
missing = [f"{name}={value}" for name, value in defaults.items() if name not in names]
if missing:
    with path.open("a", encoding="utf-8") as output:
        if existing and not existing.endswith("\n"):
            output.write("\n")
        output.write("\n".join(missing) + "\n")
print("Local service settings prepared in backend/.env. Keys were not printed. Keep this file private.")
