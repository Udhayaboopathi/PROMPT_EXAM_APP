import os
import csv
import asyncio
from motor.motor_asyncio import AsyncIOMotorClient

MONGODB_URI = os.getenv("MONGODB_URI", "mongodb://localhost:27017")
DB_NAME = os.getenv("MONGO_DB_NAME", "exam_db")

async def main():
    client = AsyncIOMotorClient(MONGODB_URI)
    db = client[DB_NAME]
    path = "students.csv"
    total = 0
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        # csv.DictReader is not async, so we must iterate synchronously and await inside
        for r in reader:
            email = (r.get("email") or "").strip().lower()
            if not email:
                continue
            doc = {
                "email": email,
                "name": (r.get("name") or "").strip(),
                "pc_number": (r.get("pc_number") or "").strip() or None,
                "ip": None,
                "status": "not_started",
                "suspicious_count": 0,
            }
            await db.students.update_one({"email": email}, {"$setOnInsert": doc}, upsert=True)
            total += 1
    print(f"Upserted {total} students into {DB_NAME}.students")

if __name__ == "__main__":
    asyncio.run(main())