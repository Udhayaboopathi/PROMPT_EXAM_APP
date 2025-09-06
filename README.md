# LAN Exam System (Enhanced & Fixed)

## Key Features
- Global & per-student timed windows
- Fullscreen enforcement, cheat detection (blur, tab hide, exit fullscreen)
- Autosave every 10s
- Form-based submission and auto-submission
- Live Admin dashboard: students, logs, submissions (+ word & char counts), answer modal
- CSV / Excel export (includes word/char counts)
- Admin Basic Auth + WS token security
- Rate limiting for partial saves, submits, cheat events
- Answer length validation (max chars configurable)
- Word & character counts stored and broadcast
- WebSocket reconnection with cleaned intervals (no timer leaks)
- In-memory rate limiter bucket cleanup
- Duration clamping for exam windows
- CSP & basic security headers

## Environment
Copy `.env.example` to `.env` and edit values.

## Run
```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8000
```

## Seed Students (Example)
```js
use exam_db
db.students.insertMany([
  { email: "alice@school.com", name: "Alice", pc_number: "PC01", status: "waiting", suspicious_count: 0 },
  { email: "bob@school.com", name: "Bob", pc_number: "PC02", status: "waiting", suspicious_count: 0 }
])
```

## URLs
- Student Login: `/exam/login`
- Admin Panel: `/admin` (Basic Auth)
- Health: `/healthz`

## Config Highlights
- `MAX_ANSWER_CHARS` caps answer length
- `MAX_DURATION_SEC` clamps exam durations
- `ANSWER_TRUNCATE_INSTEAD_OF_ERROR` (false = reject overlong; true = truncate)
- Rate limit environment vars tune frequency

## Notes
- For production: add TLS reverse proxy, consider Redis for rate limiting, store admin credentials securely.
- Multi-question & grading not implemented yet (ask if needed).

## Next Possible Enhancements
- Multi-question architecture
- Grading UI
- Docker / docker-compose
- Prometheus metrics
- Role-based admin accounts
- Redis-based distributed rate limiting

## License
Internal / educational use.