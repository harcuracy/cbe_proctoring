from app.database.database import engine
from sqlalchemy import text

with engine.connect() as conn:
    conn.execute(text("DROP TABLE IF EXISTS ai_events CASCADE"))
    conn.commit()

print("ai_events table dropped successfully.")