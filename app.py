import os
import glob
import base64
import sqlite3
from datetime import datetime, date
from flask import Flask, render_template, request, jsonify, session, redirect, url_for

app = Flask(__name__)
app.secret_key = "super_secret_proctor_key"
DB_NAME = "proctor.db"
SNAPSHOT_DIR = os.path.join("static", "snapshots")
os.makedirs(SNAPSHOT_DIR, exist_ok=True)

ADMIN_PASSWORD = "admin123"

DEFAULT_QUESTIONS = [
    ("Which data structure uses LIFO (Last In, First Out)?", "Queue", "Stack", "Array", "Tree", "Stack"),
    ("What is the time complexity of binary search?", "O(n)", "O(n^2)", "O(log n)", "O(1)", "O(log n)"),
    ("Which protocol is used to secure HTTP traffic?", "FTP", "TLS/SSL", "SMTP", "UDP", "TLS/SSL"),
    ("In SQL, which command removes all records without deleting the table?", "DROP", "DELETE", "TRUNCATE", "REMOVE", "TRUNCATE"),
    ("Which HTTP status code represents 'Unauthorized'?", "200", "401", "404", "500", "401")
]

def seed_questions_for_exam(conn, exam_id):
    for q_text, o1, o2, o3, o4, ans in DEFAULT_QUESTIONS:
        conn.execute("""
            INSERT INTO exam_questions (exam_id, question_text, opt1, opt2, opt3, opt4, correct_ans)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (exam_id, q_text, o1, o2, o3, o4, ans))

def init_db():
    with sqlite3.connect(DB_NAME) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS organizations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                org_name TEXT UNIQUE,
                org_code TEXT,
                org_type TEXT,
                created_at TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS scheduled_exams (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                org_id INTEGER,
                exam_title TEXT,
                exam_date TEXT,
                duration_mins INTEGER DEFAULT 5,
                status TEXT DEFAULT 'LIVE'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS exam_questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                exam_id INTEGER,
                question_text TEXT,
                opt1 TEXT,
                opt2 TEXT,
                opt3 TEXT,
                opt4 TEXT,
                correct_ans TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS active_sessions (
                student_id TEXT PRIMARY KEY,
                student_name TEXT,
                dob TEXT,
                org_name TEXT DEFAULT '',
                exam_title TEXT DEFAULT '',
                status TEXT DEFAULT 'ACTIVE',
                violations INTEGER DEFAULT 0,
                last_seen TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS submissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_name TEXT,
                student_id TEXT,
                dob TEXT,
                org_name TEXT DEFAULT '',
                exam_title TEXT DEFAULT '',
                score INTEGER,
                total_questions INTEGER,
                violations_count INTEGER,
                result_status TEXT DEFAULT 'PUBLISHED',
                submitted_at TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_id TEXT,
                event_type TEXT,
                details TEXT,
                snapshot_path TEXT,
                timestamp TEXT
            )
        """)
        for stmt in [
            "ALTER TABLE submissions ADD COLUMN result_status TEXT DEFAULT 'PUBLISHED'",
            "ALTER TABLE submissions ADD COLUMN org_name TEXT DEFAULT ''",
            "ALTER TABLE submissions ADD COLUMN exam_title TEXT DEFAULT ''",
            "ALTER TABLE active_sessions ADD COLUMN org_name TEXT DEFAULT ''",
            "ALTER TABLE active_sessions ADD COLUMN exam_title TEXT DEFAULT ''"
        ]:
            try:
                conn.execute(stmt)
            except sqlite3.OperationalError:
                pass

        # Seed default organization if empty
        if conn.execute("SELECT COUNT(*) FROM organizations").fetchone()[0] == 0:
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            cur = conn.execute(
                "INSERT INTO organizations (org_name, org_code, org_type, created_at) VALUES (?, ?, ?, ?)",
                ("Galgotias University", "GU-CSE", "University", now)
            )
            org_id = cur.lastrowid
            cur2 = conn.execute(
                "INSERT INTO scheduled_exams (org_id, exam_title, exam_date, duration_mins, status) VALUES (?, ?, ?, ?, ?)",
                (org_id, "Computer Science & AI Assessment", datetime.now().strftime("%Y-%m-%d 10:00"), 5, "LIVE")
            )
            seed_questions_for_exam(conn, cur2.lastrowid)

        # Ensure any existing scheduled exam has at least starter questions if none added yet
        existing_exams = conn.execute("SELECT id FROM scheduled_exams").fetchall()
        for (eid,) in existing_exams:
            q_cnt = conn.execute("SELECT COUNT(*) FROM exam_questions WHERE exam_id = ?", (eid,)).fetchone()[0]
            if q_cnt == 0:
                seed_questions_for_exam(conn, eid)

init_db()

def validate_dob(dob_str):
    try:
        parts = dob_str.split("-")
        if len(parts) != 3 or len(parts[0]) != 4:
            return False, "Invalid Date of Birth format. Year must be 4 digits (YYYY-MM-DD)."
        born = datetime.strptime(dob_str, "%Y-%m-%d").date()
        today = date.today()
        if born.year < 1950 or born >= today:
            return False, "Date of Birth must be between 1950 and today."
        age = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
        if age < 15:
            return False, f"Candidate must be at least 15 years old (entered age: {age})."
        return True, ""
    except ValueError:
        return False, "Invalid calendar Date of Birth."

# ---------------- STUDENT PORTAL ----------------
@app.route("/")
def exam_page():
    with sqlite3.connect(DB_NAME) as conn:
        conn.row_factory = sqlite3.Row
        orgs = conn.execute("SELECT * FROM organizations ORDER BY org_name").fetchall()
        exams = conn.execute("""
            SELECT e.*, o.org_name FROM scheduled_exams e
            JOIN organizations o ON e.org_id = o.id
            WHERE e.status != 'CLOSED'
            ORDER BY e.id DESC
        """).fetchall()
    return render_template("exam.html", orgs=orgs, exams=exams)

@app.route("/api/student-login", methods=["POST"])
def student_login():
    data = request.json
    student_id = data.get("student_id", "").strip()
    student_name = data.get("student_name", "").strip()
    dob = data.get("dob", "").strip()
    org_name = data.get("org_name", "").strip()
    exam_id = data.get("exam_id")
    exam_title = data.get("exam_title", "").strip()
    duration_mins = int(data.get("duration_mins", 5))

    if not student_id or not student_name or not dob or not org_name or not exam_id:
        return jsonify({"ok": False, "error": "Select University/College, Scheduled Exam, and enter Name, ID, and DOB."}), 400

    valid_dob, dob_err = validate_dob(dob)
    if not valid_dob:
        return jsonify({"ok": False, "error": dob_err}), 400

    with sqlite3.connect(DB_NAME) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT status FROM active_sessions WHERE student_id = ?", (student_id,)).fetchone()
        if row and row["status"] == "BLOCKED":
            return jsonify({"ok": False, "error": "Your Student ID is currently BLOCKED by the Admin Proctor."}), 403

        q_rows = conn.execute("SELECT id, question_text, opt1, opt2, opt3, opt4 FROM exam_questions WHERE exam_id = ? ORDER BY id", (exam_id,)).fetchall()
        if not q_rows:
            return jsonify({"ok": False, "error": "This exam currently has no questions configured by the University/College."}), 400

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute("""
            INSERT INTO active_sessions (student_id, student_name, dob, org_name, exam_title, status, violations, last_seen)
            VALUES (?, ?, ?, ?, ?, 'ACTIVE', 0, ?)
            ON CONFLICT(student_id) DO UPDATE SET
                student_name=excluded.student_name,
                dob=excluded.dob,
                org_name=excluded.org_name,
                exam_title=excluded.exam_title,
                status='ACTIVE',
                last_seen=excluded.last_seen
        """, (student_id, student_name, dob, org_name, exam_title, now))

    questions_payload = [
        {"id": q["id"], "q": q["question_text"], "options": [q["opt1"], q["opt2"], q["opt3"], q["opt4"]]}
        for q in q_rows
    ]
    return jsonify({"ok": True, "duration_mins": duration_mins, "questions": questions_payload})

@app.route("/api/check-result", methods=["POST"])
def check_result():
    data = request.json
    student_id = data.get("student_id", "").strip()
    dob = data.get("dob", "").strip()
    valid_dob, dob_err = validate_dob(dob)
    if not valid_dob:
        return jsonify({"ok": False, "error": dob_err})

    with sqlite3.connect(DB_NAME) as conn:
        conn.row_factory = sqlite3.Row
        sub = conn.execute(
            "SELECT * FROM submissions WHERE student_id = ? AND dob = ? ORDER BY id DESC LIMIT 1",
            (student_id, dob)
        ).fetchone()
    if not sub:
        return jsonify({"ok": False, "error": "No exam submission found for this Student ID and DOB."})
    return jsonify({"ok": True, "submission": dict(sub)})

@app.route("/api/heartbeat", methods=["POST"])
def heartbeat():
    data = request.json
    student_id = data.get("student_id")
    violations = data.get("violations", 0)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with sqlite3.connect(DB_NAME) as conn:
        row = conn.execute("SELECT status FROM active_sessions WHERE student_id = ?", (student_id,)).fetchone()
        status = row[0] if row else "ACTIVE"
        conn.execute("UPDATE active_sessions SET violations = ?, last_seen = ? WHERE student_id = ?", (violations, now, student_id))
    return jsonify({"status": status})

@app.route("/api/log-event", methods=["POST"])
def log_event():
    data = request.json
    student_id = data.get("student_id", "UNKNOWN")
    event_type = data.get("event_type", "VIOLATION")
    details = data.get("details", "")
    image_data = data.get("image", "")
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    snapshot_rel_path = ""
    if image_data and "," in image_data:
        img_bytes = base64.b64decode(image_data.split(",")[1])
        filename = f"{student_id}_{datetime.now().strftime('%H%M%S_%f')[:10]}.jpg"
        filepath = os.path.join(SNAPSHOT_DIR, filename)
        with open(filepath, "wb") as f:
            f.write(img_bytes)
        snapshot_rel_path = f"snapshots/{filename}"

    with sqlite3.connect(DB_NAME) as conn:
        conn.execute(
            "INSERT INTO logs (student_id, event_type, details, snapshot_path, timestamp) VALUES (?, ?, ?, ?, ?)",
            (student_id, event_type, details, snapshot_rel_path, timestamp)
        )
        conn.execute("UPDATE active_sessions SET violations = violations + 1, last_seen = ? WHERE student_id = ?", (timestamp, student_id))
    return jsonify({"status": "logged"})

@app.route("/api/submit", methods=["POST"])
def submit_exam():
    data = request.json
    student_id = data.get("student_id")
    exam_id = data.get("exam_id")
    answers = data.get("answers", {})
    violations = data.get("violations", 0)

    with sqlite3.connect(DB_NAME) as conn:
        q_rows = conn.execute("SELECT id, correct_ans FROM exam_questions WHERE exam_id = ?", (exam_id,)).fetchall()
        total_q = len(q_rows)
        score = sum(1 for qid, ans in q_rows if answers.get(str(qid)) == ans)

        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        initial_result_status = "SUSPENDED" if violations >= 3 else "PUBLISHED"

        conn.execute("""
            INSERT INTO submissions (student_name, student_id, dob, org_name, exam_title, score, total_questions, violations_count, result_status, submitted_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            data.get("student_name"), student_id, data.get("dob", ""),
            data.get("org_name", ""), data.get("exam_title", ""),
            score, total_q, violations, initial_result_status, timestamp
        ))
        conn.execute("UPDATE active_sessions SET status = 'SUBMITTED', last_seen = ? WHERE student_id = ?", (timestamp, student_id))
    return jsonify({"status": "submitted", "score": score, "total": total_q, "result_status": initial_result_status})

# ---------------- ADMIN PORTAL ----------------
@app.route("/admin", methods=["GET", "POST"])
def admin_login():
    error = ""
    if request.method == "POST":
        if request.form.get("password") == ADMIN_PASSWORD:
            session["is_admin"] = True
            return redirect(url_for("admin_dashboard"))
        error = "Invalid Admin Password."
    if session.get("is_admin"):
        return redirect(url_for("admin_dashboard"))
    return render_template("admin_login.html", error=error)

@app.route("/admin/logout")
def admin_logout():
    session.pop("is_admin", None)
    return redirect(url_for("admin_login"))

@app.route("/admin/dashboard")
def admin_dashboard():
    if not session.get("is_admin"):
        return redirect(url_for("admin_login"))
    return render_template("dashboard.html")

@app.route("/api/admin/add-org", methods=["POST"])
def add_org():
    if not session.get("is_admin"):
        return jsonify({"error": "Unauthorized"}), 401
    data = request.json
    org_name = data.get("org_name", "").strip()
    org_code = data.get("org_code", "").strip()
    org_type = data.get("org_type", "University").strip()
    if not org_name or not org_code:
        return jsonify({"ok": False, "error": "Organization Name and Code are required."}), 400
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with sqlite3.connect(DB_NAME) as conn:
            conn.execute(
                "INSERT INTO organizations (org_name, org_code, org_type, created_at) VALUES (?, ?, ?, ?)",
                (org_name, org_code, org_type, now)
            )
        return jsonify({"ok": True})
    except sqlite3.IntegrityError:
        return jsonify({"ok": False, "error": "This University/College already exists."}), 400

@app.route("/api/admin/schedule-exam", methods=["POST"])
def schedule_exam():
    if not session.get("is_admin"):
        return jsonify({"error": "Unauthorized"}), 401
    data = request.json
    org_id = data.get("org_id")
    exam_title = data.get("exam_title", "").strip()
    exam_date = data.get("exam_date", "").strip()
    duration_mins = int(data.get("duration_mins", 5))
    if not org_id or not exam_title or not exam_date:
        return jsonify({"ok": False, "error": "Select Organization and enter Exam Title & Date/Time."}), 400
    with sqlite3.connect(DB_NAME) as conn:
        conn.execute(
            "INSERT INTO scheduled_exams (org_id, exam_title, exam_date, duration_mins, status) VALUES (?, ?, ?, ?, 'LIVE')",
            (org_id, exam_title, exam_date.replace("T", " "), duration_mins)
        )
    return jsonify({"ok": True})

@app.route("/api/admin/add-question", methods=["POST"])
def add_question():
    if not session.get("is_admin"):
        return jsonify({"error": "Unauthorized"}), 401
    data = request.json
    exam_id = data.get("exam_id")
    q_text = data.get("question_text", "").strip()
    opt1 = data.get("opt1", "").strip()
    opt2 = data.get("opt2", "").strip()
    opt3 = data.get("opt3", "").strip()
    opt4 = data.get("opt4", "").strip()
    correct_ans = data.get("correct_ans", "").strip()

    if not exam_id or not q_text or not opt1 or not opt2 or not opt3 or not opt4 or not correct_ans:
        return jsonify({"ok": False, "error": "Fill in the question, all 4 options, and select the correct answer."}), 400

    with sqlite3.connect(DB_NAME) as conn:
        conn.execute("""
            INSERT INTO exam_questions (exam_id, question_text, opt1, opt2, opt3, opt4, correct_ans)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (exam_id, q_text, opt1, opt2, opt3, opt4, correct_ans))
    return jsonify({"ok": True})

@app.route("/api/admin/delete-question", methods=["POST"])
def delete_question():
    if not session.get("is_admin"):
        return jsonify({"error": "Unauthorized"}), 401
    q_id = request.json.get("question_id")
    with sqlite3.connect(DB_NAME) as conn:
        conn.execute("DELETE FROM exam_questions WHERE id = ?", (q_id,))
    return jsonify({"ok": True})

@app.route("/api/admin/toggle-exam-status", methods=["POST"])
def toggle_exam_status():
    if not session.get("is_admin"):
        return jsonify({"error": "Unauthorized"}), 401
    data = request.json
    with sqlite3.connect(DB_NAME) as conn:
        conn.execute("UPDATE scheduled_exams SET status = ? WHERE id = ?", (data.get("status"), data.get("exam_id")))
    return jsonify({"ok": True})

@app.route("/api/admin/live-data")
def admin_live_data():
    if not session.get("is_admin"):
        return jsonify({"error": "Unauthorized"}), 401
    with sqlite3.connect(DB_NAME) as conn:
        conn.row_factory = sqlite3.Row
        orgs = [dict(r) for r in conn.execute("SELECT * FROM organizations ORDER BY id DESC").fetchall()]
        exams = [dict(r) for r in conn.execute("""
            SELECT e.*, o.org_name, o.org_code FROM scheduled_exams e
            JOIN organizations o ON e.org_id = o.id
            ORDER BY e.id DESC
        """).fetchall()]
        questions = [dict(r) for r in conn.execute("""
            SELECT q.*, e.exam_title, o.org_name FROM exam_questions q
            JOIN scheduled_exams e ON q.exam_id = e.id
            JOIN organizations o ON e.org_id = o.id
            ORDER BY q.id DESC
        """).fetchall()]
        active = [dict(r) for r in conn.execute("SELECT * FROM active_sessions ORDER BY last_seen DESC").fetchall()]
        submissions = [dict(r) for r in conn.execute("SELECT * FROM submissions ORDER BY id DESC").fetchall()]
        logs = [dict(r) for r in conn.execute("SELECT * FROM logs ORDER BY id DESC").fetchall()]

        student_events = {}
        for l in logs:
            student_events.setdefault(l["student_id"], set()).add(l["event_type"])
        for s in submissions:
            s["event_types"] = list(student_events.get(s["student_id"], []))

    return jsonify({
        "orgs": orgs,
        "exams": exams,
        "questions": questions,
        "active": active,
        "submissions": submissions,
        "logs": logs
    })

@app.route("/api/admin/toggle-block", methods=["POST"])
def toggle_block():
    if not session.get("is_admin"):
        return jsonify({"error": "Unauthorized"}), 401
    data = request.json
    with sqlite3.connect(DB_NAME) as conn:
        conn.execute("UPDATE active_sessions SET status = ? WHERE student_id = ?", (data.get("status"), data.get("student_id")))
    return jsonify({"ok": True})

@app.route("/api/admin/toggle-result", methods=["POST"])
def toggle_result():
    if not session.get("is_admin"):
        return jsonify({"error": "Unauthorized"}), 401
    data = request.json
    with sqlite3.connect(DB_NAME) as conn:
        conn.execute("UPDATE submissions SET result_status = ? WHERE id = ?", (data.get("result_status"), data.get("submission_id")))
    return jsonify({"ok": True})

@app.route("/api/admin/delete-images", methods=["POST"])
def delete_images():
    if not session.get("is_admin"):
        return jsonify({"error": "Unauthorized"}), 401
    deleted_count = 0
    for filepath in glob.glob(os.path.join(SNAPSHOT_DIR, "*.jpg")):
        try:
            os.remove(filepath)
            deleted_count += 1
        except OSError:
            pass
    with sqlite3.connect(DB_NAME) as conn:
        conn.execute("UPDATE logs SET snapshot_path = '' WHERE snapshot_path != ''")
    return jsonify({"ok": True, "deleted": deleted_count})

if __name__ == "__main__":
    app.run(debug=True, port=5000)