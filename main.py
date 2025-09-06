import os
import time
import secrets
from datetime import datetime, timezone
from typing import Dict, Any, Optional, List, Deque, Tuple
from collections import defaultdict, deque

from dotenv import load_dotenv
load_dotenv()

from fastapi import (
    FastAPI,
    Request,
    Form,
    WebSocket,
    WebSocketDisconnect,
    HTTPException,
    Query,
    Depends
)
from fastapi.responses import (
    HTMLResponse,
    RedirectResponse,
    StreamingResponse,
    PlainTextResponse
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, validator
import pandas as pd
import io

from db import get_db

app = FastAPI()

# --------------------------- Config ---------------------------
MONGO_DB_NAME = os.getenv("MONGO_DB_NAME", "exam_db")
SESSION_SECRET = os.getenv("SESSION_SECRET", "super-secret-change-me")
ADMIN_USER = os.getenv("ADMIN_USER", "admin")
ADMIN_PASS = os.getenv("ADMIN_PASS", "change-me")
ADMIN_WS_TOKEN = os.getenv("ADMIN_WS_TOKEN", "admin-ws-token")
MAX_ANSWER_CHARS = int(os.getenv("MAX_ANSWER_CHARS", "20000"))
RATE_LIMIT_WINDOW_SECONDS = int(os.getenv("RATE_LIMIT_WINDOW_SECONDS", "60"))
RATE_LIMIT_MAX_EVENTS = int(os.getenv("RATE_LIMIT_MAX_EVENTS", "30"))
PARTIAL_SAVE_MIN_INTERVAL = float(os.getenv("PARTIAL_SAVE_MIN_INTERVAL", "5"))
CHEAT_EVENT_MAX_PER_WINDOW = int(os.getenv("CHEAT_EVENT_MAX_PER_WINDOW", "10"))
MAX_DURATION_SEC = int(os.getenv("MAX_DURATION_SEC", str(6 * 3600)))
ANSWER_TRUNCATE_INSTEAD_OF_ERROR = os.getenv("ANSWER_TRUNCATE_INSTEAD_OF_ERROR", "false").lower() == "true"

# --------------------------- Middleware / Assets ---------------------------
app.add_middleware(SessionMiddleware, secret_key=SESSION_SECRET, same_site="lax")
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")
security = HTTPBasic()

@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; style-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com; "
        "script-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com; "
        "connect-src 'self'; img-src 'self' data:; frame-ancestors 'self';"
    )
    return response

# --------------------------- Rate Limiting ---------------------------
RateEntry = Deque[float]
rate_buckets: Dict[str, RateEntry] = defaultdict(lambda: deque())
last_partial_save: Dict[str, float] = {}
RATE_BUCKET_EXPIRY_SECONDS = 3600
_last_cleanup_ts = 0

def rate_limit(key: str, max_events: int, window_seconds: int) -> bool:
    now = time.time()
    bucket = rate_buckets[key]
    while bucket and (now - bucket[0]) > window_seconds:
        bucket.popleft()
    if len(bucket) >= max_events:
        return False
    bucket.append(now)
    return True

def cleanup_rate_buckets():
    now = time.time()
    remove = []
    for k, dq in rate_buckets.items():
        if not dq or (now - dq[-1]) > RATE_BUCKET_EXPIRY_SECONDS:
            remove.append(k)
    for k in remove:
        rate_buckets.pop(k, None)

def maybe_cleanup_rate_buckets():
    global _last_cleanup_ts
    now = time.time()
    if now - _last_cleanup_ts > 300:
        cleanup_rate_buckets()
        _last_cleanup_ts = now

# --------------------------- Helpers ---------------------------
def clamp_duration(seconds: int) -> int:
    if seconds < 60:
        seconds = 60
    if seconds > MAX_DURATION_SEC:
        seconds = MAX_DURATION_SEC
    return seconds

def utcnow_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

def now_ts() -> int:
    return int(time.time())

def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"

def normalize_and_validate_answer(answer: str) -> str:
    if answer is None:
        return ""
    if len(answer) <= MAX_ANSWER_CHARS:
        return answer
    if ANSWER_TRUNCATE_INSTEAD_OF_ERROR:
        return answer[:MAX_ANSWER_CHARS]
    raise HTTPException(status_code=400, detail="Answer too long")

def compute_answer_stats(answer: str) -> Dict[str, int]:
    text = answer or ""
    words = text.strip().split() if text.strip() else []
    return {"word_count": len(words), "char_count": len(text)}

async def safe_send_json(ws, payload: dict) -> bool:
    try:
        await ws.send_json(payload)
        return True
    except Exception:
        return False

def require_admin(credentials: HTTPBasicCredentials = Depends(security)):
    user_ok = secrets.compare_digest(credentials.username, ADMIN_USER)
    pass_ok = secrets.compare_digest(credentials.password, ADMIN_PASS)
    if not (user_ok and pass_ok):
        raise HTTPException(status_code=401, headers={"WWW-Authenticate": "Basic"})
    return True

def require_student_session(request: Request) -> str:
    email = request.session.get("email")
    if not email:
        raise HTTPException(status_code=403, detail="Not logged in")
    return email

class StartExamPayload(BaseModel):
    duration_sec: Optional[int] = 3600
    @validator("duration_sec")
    def positive(cls, v):
        if v is not None and v <= 0:
            raise ValueError("duration_sec must be positive")
        return v

# --------------------------- Connection Manager ---------------------------
class ConnectionManager:
    def __init__(self):
        self.student_connections: Dict[str, WebSocket] = {}
        self.admin_connections: List[Tuple[WebSocket, str]] = []

    async def connect_student(self, email: str, websocket: WebSocket):
        await websocket.accept()
        self.student_connections[email] = websocket

    def disconnect_student(self, email: str):
        self.student_connections.pop(email, None)

    async def connect_admin(self, websocket: WebSocket, token: str):
        await websocket.accept()
        self.admin_connections.append((websocket, token))

    def disconnect_admin(self, websocket: WebSocket):
        self.admin_connections = [(ws, tk) for (ws, tk) in self.admin_connections if ws is not websocket]

    async def broadcast_to_admins(self, message: Dict[str, Any]):
        stale = []
        for ws, token in list(self.admin_connections):
            if not await safe_send_json(ws, message):
                stale.append(ws)
        for ws in stale:
            self.disconnect_admin(ws)

    async def broadcast_to_students(self, message: Dict[str, Any]):
        stale = []
        for email, ws in list(self.student_connections.items()):
            if not await safe_send_json(ws, message):
                stale.append(email)
        for e in stale:
            self.disconnect_student(e)

    async def send_to_student(self, email: str, message: Dict[str, Any]):
        ws = self.student_connections.get(email)
        if ws and not await safe_send_json(ws, message):
            self.disconnect_student(email)

manager = ConnectionManager()

# --------------------------- Exam State ---------------------------
async def get_global_window(db) -> Dict[str, Any]:
    cfg = await db.config.find_one({"_id": "exam_state"}) or {}
    return {"status": cfg.get("status", "locked"), "ends_at_ts": cfg.get("ends_at_ts")}

async def set_global_window(db, status: str, duration_sec: Optional[int] = None):
    if status == "started":
        duration_sec = clamp_duration(int(duration_sec or 3600))
        start = now_ts()
        ends = start + duration_sec
        await db.config.update_one(
            {"_id": "exam_state"},
            {"$set": {
                "status": "started", "started_at_ts": start,
                "ends_at_ts": ends, "duration_sec": duration_sec
            }},
            upsert=True
        )
        await manager.broadcast_to_admins({"type": "exam_state", "data": {"status": "started", "ends_at_ts": ends}})
        await manager.broadcast_to_students({"type": "START_EXAM", "ends_at_ts": ends})
    elif status == "ended":
        await db.config.update_one({"_id": "exam_state"},{"$set": {"status": "ended"}},upsert=True)
        await manager.broadcast_to_admins({"type": "exam_state", "data": {"status": "ended", "ends_at_ts": None}})
        await manager.broadcast_to_students({"type": "END_EXAM"})

async def set_student_window(db, email: str, status: str, duration_sec: Optional[int] = None):
    if status == "started":
        duration_sec = clamp_duration(int(duration_sec or 3600))
        start = now_ts()
        ends = start + duration_sec
        await db.students.update_one(
            {"email": email},
            {"$set": {"started_at_ts": start, "ends_at_ts": ends, "status": "in_progress"}},
            upsert=True
        )
        await manager.send_to_student(email, {"type": "START_EXAM", "ends_at_ts": ends})
        await broadcast_student_update(db, email)
        await manager.broadcast_to_admins({"type": "student_window", "data": {"email": email, "ends_at_ts": ends}})
    elif status == "ended":
        now = now_ts()
        await db.students.update_one({"email": email},{"$set": {"ends_at_ts": now}},upsert=True)
        await manager.send_to_student(email, {"type": "END_EXAM"})
        await broadcast_student_update(db, email)
        await manager.broadcast_to_admins({"type": "student_window", "data": {"email": email, "ends_at_ts": now}})

async def effective_window_for_student(db, email: str) -> Dict[str, Any]:
    gw = await get_global_window(db)
    s = await db.students.find_one({"email": email}) or {}
    now = now_ts()
    candidates = []
    if s.get("ends_at_ts"): candidates.append(int(s["ends_at_ts"]))
    if gw.get("status") == "started" and gw.get("ends_at_ts"): candidates.append(int(gw["ends_at_ts"]))
    if not candidates:
        return {"status": "locked", "ends_at_ts": None}
    ends = min(candidates)
    return {"status": "started" if now < ends else "ended", "ends_at_ts": ends}

# --------------------------- Broadcast Helpers ---------------------------
async def broadcast_student_update(db, email: str):
    student = await db.students.find_one({"email": email})
    if student:
        student["_id"] = str(student["_id"])
        await manager.broadcast_to_admins({"type": "student_update", "data": student})

async def broadcast_log_event(log: Dict[str, Any]):
    await manager.broadcast_to_admins({"type": "log_event", "data": log})

async def broadcast_submission_update(db, email: str):
    sub = await db.submissions.find_one({"email": email})
    if sub:
        await manager.broadcast_to_admins({
            "type": "submission_update",
            "data": {
                "email": sub.get("email"),
                "submitted_at": sub.get("submitted_at"),
                "suspicious_count": sub.get("suspicious_count", 0),
                "auto_submitted": sub.get("auto_submitted", False),
                "finalized": sub.get("finalized", False),
                "answer": sub.get("answer", ""),
                "word_count": sub.get("word_count", 0),
                "char_count": sub.get("char_count", 0),
            }
        })

# --------------------------- Force Finalize ALL ---------------------------
async def finalize_and_end_all(db):
    """
    Finalize every student (newly finalize only if not already).
    Always log 'Exam ended (End All)' for each student.
    Return (newly_finalized_count, total_students).
    """
    now_iso = utcnow_iso()
    newly_finalized = 0
    total_students = 0
    cursor = db.students.find({})
    async for student in cursor:
        total_students += 1
        email = student.get("email")
        if not email:
            continue
        sub = await db.submissions.find_one({"email": email})
        already_final = sub and sub.get("finalized")
        if not already_final:
            answer = (sub or {}).get("answer", "")
            suspicious_count = int(student.get("suspicious_count", 0))
            word_count = sub.get("word_count", 0) if sub else (len(answer.strip().split()) if answer.strip() else 0)
            char_count = sub.get("char_count", 0) if sub else len(answer)
            log_doc_ff = {
                "email": email,
                "ip": student.get("ip"),
                "action": "Force finalize (End All)",
                "timestamp": now_iso
            }
            await db.logs.insert_one(log_doc_ff)
            await broadcast_log_event(log_doc_ff)
            await db.submissions.update_one(
                {"email": email},
                {"$set": {
                    "answer": answer,
                    "submitted_at": now_iso,
                    "ip": student.get("ip"),
                    "suspicious_count": suspicious_count,
                    "finalized": True,
                    "auto_submitted": True,
                    "word_count": word_count,
                    "char_count": char_count
                }},
                upsert=True
            )
            newly_finalized += 1
        # Ensure status = submitted
        await db.students.update_one({"email": email}, {"$set": {"status": "submitted"}})
        # Log universal end
        log_doc_end = {
            "email": email,
            "ip": student.get("ip"),
            "action": "Exam ended (End All)",
            "timestamp": now_iso
        }
        await db.logs.insert_one(log_doc_end)
        await broadcast_log_event(log_doc_end)
        await broadcast_submission_update(db, email)
        await broadcast_student_update(db, email)
    return newly_finalized, total_students

# --------------------------- Startup ---------------------------
@app.on_event("startup")
async def init_indexes():
    db = await get_db(MONGO_DB_NAME)
    await db.students.create_index("email", unique=True)
    await db.submissions.create_index("email", unique=True)
    await db.submissions.create_index("submitted_at")
    await db.logs.create_index([("timestamp", -1)])
    await db.config.create_index("status")
    print("[INIT] Indexes ensured.")

# --------------------------- Basic Routes ---------------------------
@app.get("/", include_in_schema=False)
async def root():
    return RedirectResponse(url="/exam/login")

@app.get("/exam/login", response_class=HTMLResponse)
async def exam_login_page(request: Request):
    return templates.TemplateResponse("login.html", {"request": request})

@app.post("/exam/login")
async def exam_login(request: Request, email: str = Form(...)):
    email = (email or "").strip().lower()
    db = await get_db(MONGO_DB_NAME)
    student = await db.students.find_one({"email": email})
    if not student:
        return templates.TemplateResponse("login.html", {"request": request, "error": "Invalid email. Contact invigilator."}, status_code=400)
    if student.get("status") == "submitted":
        return templates.TemplateResponse("login.html", {"request": request, "error": "Already submitted. Contact invigilator."}, status_code=400)
    ip = client_ip(request)
    await db.students.update_one(
        {"email": email},
        {"$set": {"ip": ip, "status": "waiting"}, "$setOnInsert": {"suspicious_count": 0}},
        upsert=True
    )
    await db.submissions.update_one(
        {"email": email},
        {"$setOnInsert": {
            "email": email,
            "answer": "",
            "ip": ip,
            "suspicious_count": student.get("suspicious_count", 0) if student else 0,
            "finalized": False,
            "submitted_at": None,
            "autosaved_at": None,
            "auto_submitted": False,
            "word_count": 0,
            "char_count": 0
        }},
        upsert=True
    )
    request.session["email"] = email
    return RedirectResponse(url="/student", status_code=302)

@app.get("/student", response_class=HTMLResponse)
async def student_waiting_page(request: Request):
    email = request.session.get("email")
    if not email:
        return RedirectResponse(url="/exam/login")
    db = await get_db(MONGO_DB_NAME)
    student = await db.students.find_one({"email": email})
    if not student:
        return RedirectResponse(url="/exam/login")
    win = await effective_window_for_student(db, email)
    if win["status"] == "started":
        return RedirectResponse(url="/exam", status_code=302)
    return templates.TemplateResponse("student.html", {
        "request": request,
        "email": email,
        "student_name": student.get("name", ""),
        "pc_number": student.get("pc_number", ""),
        "status": student.get("status", "waiting"),
    })

@app.get("/exam", response_class=HTMLResponse)
async def exam_page(request: Request):
    email = request.session.get("email")
    if not email:
        return RedirectResponse(url="/exam/login")
    db = await get_db(MONGO_DB_NAME)
    student = await db.students.find_one({"email": email})
    if not student:
        return RedirectResponse(url="/exam/login")
    submission = await db.submissions.find_one({"email": email})
    win = await effective_window_for_student(db, email)
    if win["status"] == "locked":
        return RedirectResponse(url="/student")
    is_submitted = student.get("status") == "submitted" or (submission and submission.get("finalized"))
    can_edit = (win["status"] == "started") and (not is_submitted)
    return templates.TemplateResponse("exam.html", {
        "request": request,
        "email": email,
        "student_name": student.get("name", ""),
        "pc_number": student.get("pc_number", ""),
        "suspicious_count": student.get("suspicious_count", 0),
        "answer": (submission or {}).get("answer", ""),
        "is_submitted": is_submitted,
        "can_edit": can_edit,
        "exam_state": win["status"],
        "ends_at_ts": win["ends_at_ts"] or "",
    })

@app.get("/exam/window")
async def exam_window(request: Request):
    email = require_student_session(request)
    db = await get_db(MONGO_DB_NAME)
    win = await effective_window_for_student(db, email)
    return {"status": win["status"], "ends_at_ts": win["ends_at_ts"]}

@app.post("/exam/partial_save")
async def exam_partial_save(request: Request, answer: str = Form(...)):
    email = require_student_session(request)
    db = await get_db(MONGO_DB_NAME)
    now = time.time()
    last = last_partial_save.get(email, 0)
    if (now - last) < PARTIAL_SAVE_MIN_INTERVAL:
        return {"status": "ignored", "reason": "too_frequent"}
    if not rate_limit(f"partial:{email}", RATE_LIMIT_MAX_EVENTS, RATE_LIMIT_WINDOW_SECONDS):
        return {"status": "ignored", "reason": "rate_limited"}
    try:
        answer = normalize_and_validate_answer(answer)
    except HTTPException as e:
        return {"status": "error", "reason": e.detail, "max_chars": MAX_ANSWER_CHARS}
    win = await effective_window_for_student(db, email)
    if win["status"] != "started":
        return {"status": "ignored", "reason": "not_started_or_ended"}
    ip = client_ip(request)
    now_iso = utcnow_iso()
    stats = compute_answer_stats(answer)
    await db.submissions.update_one(
        {"email": email},
        {"$set": {
            "answer": answer,
            "autosaved_at": now_iso,
            "ip": ip,
            "word_count": stats["word_count"],
            "char_count": stats["char_count"]
        }, "$setOnInsert": {"finalized": False}},
        upsert=True
    )
    last_partial_save[email] = now
    await broadcast_student_update(db, email)
    maybe_cleanup_rate_buckets()
    return {"status": "ok", "autosaved_at": now_iso}

@app.post("/exam/submit")
async def exam_submit(request: Request, answer: str = Form(...)):
    email = require_student_session(request)
    db = await get_db(MONGO_DB_NAME)
    if not rate_limit(f"submit:{email}", 5, RATE_LIMIT_WINDOW_SECONDS):
        raise HTTPException(status_code=429, detail="Too many submit attempts")
    existing = await db.submissions.find_one({"email": email})
    if existing and existing.get("finalized"):
        return {"status": "already_submitted", "submitted_at": existing.get("submitted_at")}
    try:
        answer = normalize_and_validate_answer(answer)
    except HTTPException as e:
        return {"status": "error", "reason": e.detail, "max_chars": MAX_ANSWER_CHARS}
    win = await effective_window_for_student(db, email)
    if win["status"] == "locked":
        return {"status": "ignored", "reason": "not_started"}
    ip = client_ip(request)
    now_iso = utcnow_iso()
    student = await db.students.find_one({"email": email})
    suspicious_count = int(student.get("suspicious_count", 0)) if student else 0
    stats = compute_answer_stats(answer)
    await db.submissions.update_one(
        {"email": email},
        {"$set": {
            "answer": answer,
            "submitted_at": now_iso,
            "ip": ip,
            "suspicious_count": suspicious_count,
            "finalized": True,
            "auto_submitted": (win["status"] == "ended"),
            "word_count": stats["word_count"],
            "char_count": stats["char_count"]
        }},
        upsert=True
    )
    await db.students.update_one({"email": email}, {"$set": {"status": "submitted"}})
    await broadcast_student_update(db, email)
    await broadcast_submission_update(db, email)
    maybe_cleanup_rate_buckets()
    return {"status": "submitted", "submitted_at": now_iso}

@app.post("/exam/cheat_event")
async def exam_cheat_event(
    request: Request,
    action: str = Form(...),
    answer: Optional[str] = Form(None)
):
    email = require_student_session(request)
    db = await get_db(MONGO_DB_NAME)
    if not rate_limit(f"cheat:{email}", CHEAT_EVENT_MAX_PER_WINDOW, RATE_LIMIT_WINDOW_SECONDS):
        return {"status": "ignored", "reason": "rate_limited"}
    existing = await db.submissions.find_one({"email": email})
    if existing and existing.get("finalized"):
        return {"status": "ignored", "reason": "already_submitted"}
    win = await effective_window_for_student(db, email)
    if win["status"] != "started":
        return {"status": "ignored", "reason": "not_started"}
    if answer is not None:
        try:
            answer = normalize_and_validate_answer(answer)
        except HTTPException:
            answer = (existing or {}).get("answer", "")
    else:
        answer = (existing or {}).get("answer", "")
    ip = client_ip(request)
    now_iso = utcnow_iso()
    student = await db.students.find_one({"email": email})
    new_count = int(student.get("suspicious_count", 0)) + 1 if student else 1
    await db.students.update_one({"email": email}, {"$set": {"suspicious_count": new_count}})
    log_doc = {"email": email, "ip": ip, "action": action, "timestamp": now_iso}
    await db.logs.insert_one(log_doc)
    await broadcast_log_event(log_doc)
    stats = compute_answer_stats(answer)
    await db.submissions.update_one(
        {"email": email},
        {"$set": {
            "answer": answer,
            "submitted_at": now_iso,
            "ip": ip,
            "suspicious_count": new_count,
            "finalized": True,
            "auto_submitted": True,
            "word_count": stats["word_count"],
            "char_count": stats["char_count"]
        }},
        upsert=True
    )
    await db.students.update_one({"email": email}, {"$set": {"status": "submitted"}})
    await broadcast_submission_update(db, email)
    await broadcast_student_update(db, email)
    maybe_cleanup_rate_buckets()
    return {"status": "auto_submitted", "timestamp": now_iso, "suspicious_count": new_count}

@app.get("/exam/submitted", response_class=HTMLResponse)
async def exam_submitted_page(request: Request):
    email = request.session.get("email")
    db = await get_db(MONGO_DB_NAME)
    submission = await db.submissions.find_one({"email": email}) if email else None
    suspicious_logs: List[Dict[str, Any]] = []
    suspicious_count = 0
    if email:
        async for l in db.logs.find({"email": email}).sort("timestamp", 1):
            suspicious_logs.append({
                "timestamp": l.get("timestamp"),
                "action": l.get("action"),
                "ip": l.get("ip")
            })
        student = await db.students.find_one({"email": email})
        suspicious_count = int(student.get("suspicious_count", 0)) if student else 0
    return templates.TemplateResponse("submitted.html", {
        "request": request,
        "email": email,
        "submitted_at": submission.get("submitted_at") if submission else None,
        "suspicious_count": suspicious_count,
        "suspicious_logs": suspicious_logs,
        "answer_len": len(submission.get("answer", "")) if submission else 0
    })

@app.get("/exam/logout")
async def exam_logout(request: Request):
    request.session.pop("email", None)
    return RedirectResponse(url="/exam/login")

# --------------------------- WS Student ---------------------------
@app.websocket("/ws/student")
async def ws_student(websocket: WebSocket, email: Optional[str] = Query(default=None)):
    user_email = (email or "").strip().lower()
    if not user_email:
        try:
            await websocket.close(code=1008)
        finally:
            return
    await websocket.accept()
    db = await get_db(MONGO_DB_NAME)
    try:
        win = await effective_window_for_student(db, user_email)
        student_doc = await db.students.find_one({"email": user_email})
        if not student_doc or student_doc.get("status") != "submitted":
            await db.students.update_one(
                {"email": user_email},
                {"$set": {"status": "in_progress" if win["status"] == "started" else "waiting"}},
                upsert=True
            )
            await broadcast_student_update(db, user_email)

        manager.student_connections[user_email] = websocket
        if not await safe_send_json(websocket, {
            "type": "exam_window",
            "status": win["status"],
            "ends_at_ts": win["ends_at_ts"],
        }):
            manager.disconnect_student(user_email)
            return

        while True:
            try:
                msg = await websocket.receive_json()
            except WebSocketDisconnect:
                break
            except Exception:
                break
            if isinstance(msg, dict) and msg.get("type") == "PING":
                if not await safe_send_json(websocket, {"type": "PONG", "time": utcnow_iso()}):
                    break
    finally:
        try:
            student = await db.students.find_one({"email": user_email})
            if student and student.get("status") not in ("submitted",):
                if student.get("status") in ("waiting", "in_progress"):
                    await db.students.update_one(
                        {"email": user_email},
                        {"$set": {"status": "disconnected"}}
                    )
                    await broadcast_student_update(db, user_email)
        except Exception:
            pass
        manager.disconnect_student(user_email)

# --------------------------- WS Admin ---------------------------
@app.websocket("/ws/admin")
async def ws_admin(websocket: WebSocket, token: Optional[str] = Query(default=None)):
    if not (token and secrets.compare_digest(token, ADMIN_WS_TOKEN)):
        await websocket.close(code=1008)
        return

    await manager.connect_admin(websocket, token)
    db = await get_db(MONGO_DB_NAME)

    gw = await get_global_window(db)
    await safe_send_json(websocket, {"type": "exam_state", "data": {"status": gw["status"], "ends_at_ts": gw["ends_at_ts"]}})

    students = []
    async for s in db.students.find({}):
        s["_id"] = str(s["_id"])
        students.append(s)
    await safe_send_json(websocket, {"type": "initial_students", "data": students})

    subs_meta = []
    async for sub in db.submissions.find({"finalized": True}):
        subs_meta.append({
            "email": sub.get("email"),
            "submitted_at": sub.get("submitted_at"),
            "suspicious_count": sub.get("suspicious_count", 0),
            "auto_submitted": sub.get("auto_submitted", False),
            "finalized": sub.get("finalized", False),
            "answer": sub.get("answer", ""),
            "word_count": sub.get("word_count", 0),
            "char_count": sub.get("char_count", 0)
        })
    await safe_send_json(websocket, {"type": "initial_submissions", "data": subs_meta})

    logs = []
    async for l in db.logs.find({}).sort("timestamp", -1).limit(200):
        l["_id"] = str(l["_id"])
        logs.append(l)
    await safe_send_json(websocket, {"type": "initial_logs", "data": logs})

    try:
        while True:
            try:
                msg = await websocket.receive_json()
            except WebSocketDisconnect:
                break
            except Exception:
                break

            cmd = (msg.get("cmd") or "").upper()
            if cmd == "START_EXAM":
                duration_sec = clamp_duration(int(msg.get("duration_sec") or 3600))
                await set_global_window(db, "started", duration_sec)
                await safe_send_json(websocket, {"type": "ack", "cmd": "START_EXAM"})
            elif cmd == "END_EXAM":
                force_finalize = bool(msg.get("force_finalize", True))
                newly_finalized = 0
                total_students = 0
                if force_finalize:
                    newly_finalized, total_students = await finalize_and_end_all(db)
                await set_global_window(db, "ended")
                await safe_send_json(websocket, {
                    "type": "ack",
                    "cmd": "END_EXAM",
                    "finalized_count": newly_finalized,
                    "total_students": total_students,
                    "status": "ended"
                })
            elif cmd == "START_STUDENT":
                email = (msg.get("email") or "").strip().lower()
                duration_sec = clamp_duration(int(msg.get("duration_sec") or 3600))
                if email:
                    await set_student_window(db, email, "started", duration_sec)
                    await safe_send_json(websocket, {"type": "ack", "cmd": "START_STUDENT", "email": email})
            elif cmd == "END_STUDENT":
                email = (msg.get("email") or "").strip().lower()
                if email:
                    await set_student_window(db, email, "ended")
                    await safe_send_json(websocket, {"type": "ack", "cmd": "END_STUDENT", "email": email})
            elif cmd == "FORCE_FULLSCREEN":
                await manager.broadcast_to_students({"type": "FORCE_FULLSCREEN"})
                await safe_send_json(websocket, {"type": "ack", "cmd": "FORCE_FULLSCREEN"})
            elif cmd == "GET_ANSWER":
                email = (msg.get("email") or "").strip().lower()
                if email:
                    sub = await db.submissions.find_one({"email": email})
                    if sub and sub.get("finalized"):
                        await safe_send_json(websocket, {
                            "type": "answer_payload",
                            "data": {
                                "email": email,
                                "answer": sub.get("answer", ""),
                                "submitted_at": sub.get("submitted_at"),
                                "suspicious_count": sub.get("suspicious_count", 0),
                                "auto_submitted": sub.get("auto_submitted", False),
                                "word_count": sub.get("word_count", 0),
                                "char_count": sub.get("char_count", 0)
                            }
                        })
    finally:
        manager.disconnect_admin(websocket)

# --------------------------- Admin HTTP ---------------------------
@app.get("/admin", response_class=HTMLResponse)
async def admin_page(request: Request, _: bool = Depends(require_admin)):
    return templates.TemplateResponse("admin.html", {"request": request, "ws_token": ADMIN_WS_TOKEN})

@app.post("/admin/start")
async def admin_start_exam(duration_min: int = Form(60), _: bool = Depends(require_admin)):
    db = await get_db(MONGO_DB_NAME)
    duration_sec = clamp_duration(int(duration_min) * 60)
    await set_global_window(db, "started", duration_sec=duration_sec)
    return {"status": "started", "time": utcnow_iso(), "duration_sec": duration_sec}

@app.post("/admin/end")
async def admin_end_exam(force_finalize: bool = Form(False), _: bool = Depends(require_admin)):
    db = await get_db(MONGO_DB_NAME)
    newly_finalized = 0
    total_students = 0
    if force_finalize:
        newly_finalized, total_students = await finalize_and_end_all(db)
    await set_global_window(db, "ended")
    return {
        "status": "ended",
        "time": utcnow_iso(),
        "finalized_count": newly_finalized,
        "total_students": total_students
    }

@app.post("/admin/start_student")
async def admin_start_student(email: str = Form(...), duration_min: int = Form(60), _: bool = Depends(require_admin)):
    db = await get_db(MONGO_DB_NAME)
    email_norm = email.strip().lower()
    duration_sec = clamp_duration(int(duration_min) * 60)
    await set_student_window(db, email_norm, "started", duration_sec=duration_sec)
    return {"status": "started", "email": email_norm, "ends_at_ts": now_ts() + duration_sec}

@app.post("/admin/end_student")
async def admin_end_student(email: str = Form(...), _: bool = Depends(require_admin)):
    db = await get_db(MONGO_DB_NAME)
    email_norm = email.strip().lower()
    await set_student_window(db, email_norm, "ended")
    return {"status": "ended", "email": email_norm, "time": utcnow_iso()}

@app.get("/admin/students")
async def admin_list_students(_: bool = Depends(require_admin)):
    db = await get_db(MONGO_DB_NAME)
    out = []
    async for s in db.students.find({}):
        s["_id"] = str(s["_id"])
        out.append(s)
    return out

@app.get("/admin/logs")
async def admin_list_logs(_: bool = Depends(require_admin)):
    db = await get_db(MONGO_DB_NAME)
    out = []
    async for l in db.logs.find({}).sort("timestamp", -1).limit(1000):
        l["_id"] = str(l["_id"])
        out.append(l)
    return out

@app.get("/admin/submissions")
async def admin_list_submissions(email: Optional[str] = Query(default=None), _: bool = Depends(require_admin)):
    db = await get_db(MONGO_DB_NAME)
    q = {}
    if email:
        q["email"] = email.strip().lower()
    out = []
    async for sub in db.submissions.find(q, {
        "answer": 1, "email": 1, "submitted_at": 1,
        "suspicious_count": 1, "auto_submitted": 1, "finalized": 1,
        "word_count": 1, "char_count": 1
    }).sort("submitted_at", -1):
        out.append({
            "email": sub.get("email"),
            "submitted_at": sub.get("submitted_at"),
            "suspicious_count": sub.get("suspicious_count", 0),
            "auto_submitted": sub.get("auto_submitted", False),
            "finalized": sub.get("finalized", False),
            "answer": sub.get("answer", ""),
            "word_count": sub.get("word_count", 0),
            "char_count": sub.get("char_count", 0)
        })
    return out

@app.get("/admin/export")
async def admin_export(format: str = Query(default="csv", pattern="^(csv|xlsx)$"), _: bool = Depends(require_admin)):
    db = await get_db(MONGO_DB_NAME)
    records = []
    async for s in db.submissions.find({}):
        records.append({
            "email": s.get("email"),
            "answer": s.get("answer", ""),
            "submitted_at": s.get("submitted_at"),
            "ip": s.get("ip"),
            "suspicious_count": s.get("suspicious_count", 0),
            "finalized": s.get("finalized", False),
            "auto_submitted": s.get("auto_submitted", False),
            "word_count": s.get("word_count", 0),
            "char_count": s.get("char_count", 0)
        })
    df = pd.DataFrame.from_records(records)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    if format == "csv":
        buf = io.StringIO()
        df.to_csv(buf, index=False)
        buf.seek(0)
        headers = {"Content-Disposition": f'attachment; filename="submissions_{ts}.csv"'}
        return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv", headers=headers)
    else:
        xbuf = io.BytesIO()
        with pd.ExcelWriter(xbuf, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="submissions")
        xbuf.seek(0)
        headers = {"Content-Disposition": f'attachment; filename="submissions_{ts}.xlsx"'}
        return StreamingResponse(
            iter([xbuf.getvalue()]),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers=headers
        )

@app.get("/healthz")
async def healthz():
    return PlainTextResponse("ok")