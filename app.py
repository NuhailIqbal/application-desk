"""A private application tracker with scoped, idempotent agent ingestion."""

from contextlib import asynccontextmanager, contextmanager
import csv
from datetime import date, datetime, timedelta, timezone
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, ValidationError, model_validator

ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("DESK_DB", ROOT / "data" / "desk.sqlite"))
DEMO = os.environ.get("DESK_DEMO") == "1"
OWNER_TOKEN = os.environ.get("DESK_OWNER_TOKEN", "")
COOKIE_SECURE = os.environ.get("DESK_SECURE_COOKIE", "0") == "1"
SESSION_COOKIE = "application_desk_session"
SESSION_TTL = 12 * 3600
STAGES = ["applied", "replied", "interview", "offer", "accepted", "rejected", "withdrawn"]
FINAL = {"accepted", "rejected", "withdrawn"}

Stage = Literal["applied", "replied", "interview", "offer", "accepted", "rejected", "withdrawn"]
Arrangement = Literal["remote", "hybrid", "onsite", "unknown"]
Period = Literal["hour", "month", "year"]
Text120 = Annotated[str, Field(min_length=1, max_length=120)]
Summary = Annotated[str, Field(min_length=1, max_length=2000)]
Money = Annotated[int, Field(ge=1, le=1_000_000_000)]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
EventId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9._~-]{1,128}$")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Application(Input):
    company: Text120
    role: Text120
    summary: Summary
    url: HttpUrl | None = None
    location: Text120 | None = None
    arrangement: Arrangement = "unknown"
    stage: Stage = "applied"
    applied_on: date | None = None
    salary_min: Money | None = None
    salary_max: Money | None = None
    currency: Currency | None = None
    pay_period: Period | None = None
    interview_at: AwareDatetime | None = None
    follow_up_on: date | None = None

    @model_validator(mode="after")
    def salary_consistent(self):
        if self.salary_min is not None or self.salary_max is not None:
            if not self.currency or not self.pay_period:
                raise ValueError("Salary requires a currency and pay period.")
            if self.salary_min and self.salary_max and self.salary_min > self.salary_max:
                raise ValueError("The salary minimum exceeds the maximum.")
        return self


class Change(Input):
    stage: Stage | None = None
    summary: Summary | None = None
    applied_on: date | None = None
    salary_min: Money | None = None
    salary_max: Money | None = None
    currency: Currency | None = None
    pay_period: Period | None = None
    interview_at: AwareDatetime | None = None
    follow_up_on: date | None = None
    note: Annotated[str, Field(max_length=1000)] = ""
    request_id: EventId | None = None
    expected_stage: Stage | None = None
    expected_updated_at: str | None = Field(default=None, max_length=64)


class AgentName(Input):
    name: Text120


class Login(Input):
    token: str = Field(min_length=1, max_length=512)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@contextmanager
def database(write=False):
    db = sqlite3.connect(DB_PATH, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys = ON")
        with db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        db.close()


def sign_session(timestamp):
    return hmac.new(OWNER_TOKEN.encode(), timestamp.encode(), hashlib.sha256).hexdigest()


def owner(request: Request):
    if DEMO:
        return
    timestamp, _, signature = request.cookies.get(SESSION_COOKIE, "").partition(".")
    if (
        not timestamp.isascii() or not timestamp.isdigit() or len(timestamp) > 12
        or not 0 <= time.time() - int(timestamp) <= SESSION_TTL
        or not hmac.compare_digest(signature.encode(), sign_session(timestamp).encode())
    ):
        raise HTTPException(401, "Sign in to access this workspace.")


def owner_write(request: Request):
    owner(request)
    if request.headers.get("x-desk-client") != "dashboard":
        raise HTTPException(403, "Owner writes require the dashboard request header.")


def agent_key(authorization: Annotated[str | None, Header()] = None):
    prefix, _, key = (authorization or "").partition(" ")
    if prefix.lower() != "bearer" or not key.startswith("desk_") or len(key) > 160:
        raise HTTPException(401, "Use an agent API key in the Authorization header.")
    return digest(key)


def agent_for(db, key_hash):
    agent = db.execute(
        "SELECT id, name FROM agents WHERE key_hash=? AND active=1", (key_hash,)
    ).fetchone()
    if agent is None:
        raise HTTPException(401, "Invalid or revoked agent key.")
    return agent


def application_data(db, app_id, agent_id=None):
    row = db.execute(
        """
        SELECT a.*, COALESCE(g.name, 'Manual') AS source FROM applications a
        LEFT JOIN agents g ON g.id=a.agent_id WHERE a.id=?
        """,
        (app_id,),
    ).fetchone()
    if row is None or (agent_id is not None and agent_id != row["agent_id"]):
        raise HTTPException(404, "Application not found.")
    return {
        **json.loads(row["data"]), "id": row["id"], "agent_id": row["agent_id"],
        "source": row["source"], "external_id": row["external_id"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }


def fingerprint(item):
    return encode([" ".join(value.casefold().split()) for value in (item.company, item.role)])


def log(db, app_id, actor, before, stage, note):
    db.execute(
        "INSERT INTO events(app_id,actor,previous_stage,stage,note,created_at) VALUES (?,?,?,?,?,?)",
        (app_id, actor, before, stage, note, now()),
    )


def insert(db, item, actor, agent_id=None, external_id=None):
    stamp = now()
    values = item.model_dump(mode="json")
    values["applied_on"] = values["applied_on"] or datetime.now(timezone.utc).date().isoformat()
    try:
        row = db.execute(
            """INSERT INTO applications(agent_id,external_id,fingerprint,data,created_at,updated_at)
               VALUES (?,?,?,?,?,?)""",
            (agent_id, external_id, fingerprint(item), encode(values), stamp, stamp),
        )
    except sqlite3.IntegrityError as error:
        if "applications.fingerprint" not in str(error):
            raise
        raise HTTPException(409, "This company and role are already tracked.") from None
    log(db, row.lastrowid, actor, None, item.stage, "Application logged.")
    return application_data(db, row.lastrowid)


def change(db, app_id, patch, actor, agent_id=None):
    current = application_data(db, app_id, agent_id)
    key = patch.request_id
    hashed = digest(encode(patch.model_dump(mode="json", exclude_unset=True)))
    if key and agent_id is not None:
        original = db.execute(
            "SELECT payload_hash FROM operations WHERE app_id=? AND request_id=?", (app_id, key),
        ).fetchone()
        if original is not None:
            if original["payload_hash"] != hashed:
                raise HTTPException(409, "This request_id was already used for a different update.")
            return current
    if patch.expected_updated_at and patch.expected_updated_at != current["updated_at"]:
        raise HTTPException(409, "This application changed. Reopen it before editing.")
    before = current["stage"]
    if patch.expected_stage and before != patch.expected_stage:
        raise HTTPException(409, f"Current stage is {before}. Refresh before updating.")
    if agent_id is not None and patch.stage and patch.stage != before:
        if before in FINAL or STAGES.index(patch.stage) < STAGES.index(before):
            raise HTTPException(409, "Ask the owner to correct or reopen this outcome.")

    changes = patch.model_dump(mode="json", exclude_unset=True, exclude={
        "note", "request_id", "expected_stage", "expected_updated_at",
    })
    saved = {field: current[field] for field in Application.model_fields}
    try:
        updated = Application.model_validate({**saved, **changes}).model_dump(mode="json")
    except ValidationError as error:
        raise HTTPException(422, error.errors()[0]["msg"]) from None

    if updated != saved or patch.note:
        db.execute("UPDATE applications SET data=?,updated_at=? WHERE id=?", (encode(updated), now(), app_id))
        log(db, app_id, actor, before, updated["stage"], patch.note or "Application details updated.")
    if key and agent_id is not None:
        db.execute(
            "INSERT INTO operations(app_id,request_id,payload_hash) VALUES (?,?,?)", (app_id, key, hashed),
        )
    return application_data(db, app_id)


SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  key_hash TEXT NOT NULL UNIQUE, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS applications (
  id INTEGER PRIMARY KEY, agent_id INTEGER REFERENCES agents(id), external_id TEXT,
  fingerprint TEXT NOT NULL UNIQUE, data TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE(agent_id, external_id)
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, app_id INTEGER NOT NULL REFERENCES applications(id), actor TEXT NOT NULL,
  previous_stage TEXT, stage TEXT NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS event_application ON events(app_id,id);
CREATE TABLE IF NOT EXISTS operations (
  app_id INTEGER NOT NULL REFERENCES applications(id), request_id TEXT NOT NULL,
  payload_hash TEXT NOT NULL, PRIMARY KEY (app_id,request_id)
);
"""


def seed(db):
    if db.execute("SELECT 1 FROM applications LIMIT 1").fetchone():
        return
    for name in ("Muse Agent 1", "Muse Agent 2"):
        db.execute("INSERT INTO agents(name,key_hash,created_at) VALUES (?,?,?)",
                   (name, digest(secrets.token_urlsafe(32)), now()))
    today = datetime.now(timezone.utc)
    sample = [
        ("Orbitline", "AI Automation Engineer", "interview", "remote", "Worldwide", 2000, 2800, "USD", 1),
        ("Northstar Studio", "Integrations Engineer", "replied", "remote", "UAE · remote", 1800, 2500, "USD", 2),
        ("Cedar & Code", "Python Automation Developer", "applied", "hybrid", "Lahore", 160000, 210000, "PKR", 1),
        ("Bluekite Labs", "Applied AI Engineer", "offer", "remote", "Worldwide", 2400, 3200, "USD", 2),
        ("Fieldnote", "Technical Solutions Engineer", "applied", "hybrid", "Lahore", 175000, 220000, "PKR", 2),
        ("Juniper Systems", "AI Implementation Engineer", "rejected", "remote", "Worldwide", None, None, None, 1),
        ("Formwell", "Workflow Engineer", "applied", "remote", "Pakistan", 150000, 195000, "PKR", 1),
    ]
    app_notes = [
        "Shared the WhatsApp CRM demo and explained duplicate webhook handling. The team booked a technical screen.",
        "Led with the API integration case study. The recruiter asked about availability and start date.",
        "Tailored the application around Python, PostgreSQL, and CRM sync retries.",
        "Shared the RAG evaluation harness and its regression report. A written offer is under review.",
        "Included the voice calling demo and described the production handoff.",
        "Submitted a tailored CV and AI implementation case study.",
        "Shared a walkthrough of workflow routing and operator review.",
    ]
    for index, (company, role, stage, arrangement, location, low, high, curr, agent_id) in enumerate(sample):
        actor = f"Muse Agent {agent_id}"
        item = Application(
            company=company, role=role, summary=app_notes[index], arrangement=arrangement,
            location=location, applied_on=(today - timedelta(days=index + 1)).date(),
            salary_min=low, salary_max=high, currency=curr, pay_period="month" if curr else None,
            interview_at=today + timedelta(days=2) if stage == "interview" else None,
            follow_up_on=(today + timedelta(days=index - 2)).date() if stage in ("replied", "applied") else None,
        )
        record = insert(db, item, actor, agent_id, f"demo-{index+1}")
        if stage != "applied":
            change(db, record["id"], Change(stage=stage, note=app_notes[index]), actor)


@asynccontextmanager
async def lifespan(_app):
    if not DEMO and len(OWNER_TOKEN) < 24:
        raise RuntimeError("Set DESK_OWNER_TOKEN to a strong secret of at least 24 characters.")
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with database() as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(SCHEMA)
    if DEMO:
        with database(write=True) as db:
            seed(db)
    yield


app = FastAPI(title="Application Desk", version="1.0.0", lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=ROOT / "static"), name="assets")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/health", include_in_schema=False)
def health():
    with database() as db:
        db.execute("SELECT id FROM applications LIMIT 1").fetchone()
    return {"status": "ok"}


@app.get("/api/session")
def session(request: Request):
    owner(request)
    return {"authenticated": True, "demo": DEMO}


@app.post("/api/session")
def login(body: Login, request: Request, response: Response):
    if request.headers.get("x-desk-client") != "dashboard":
        raise HTTPException(403, "Sign in through the dashboard.")
    if not DEMO and not hmac.compare_digest(body.token.encode(), OWNER_TOKEN.encode()):
        raise HTTPException(401, "Invalid workspace access token.")
    stamp = str(int(time.time()))
    response.set_cookie(SESSION_COOKIE, f"{stamp}.{sign_session(stamp)}", max_age=SESSION_TTL,
                        httponly=True, secure=COOKIE_SECURE, samesite="strict")
    return {"authenticated": True, "demo": DEMO}


@app.delete("/api/session", dependencies=[Depends(owner_write)])
def logout(response: Response):
    response.delete_cookie(SESSION_COOKIE, httponly=True, secure=COOKIE_SECURE, samesite="strict")
    return {"authenticated": False}


@app.get("/api/state", dependencies=[Depends(owner)])
def state(response: Response):
    response.headers["Cache-Control"] = "no-store"
    with database() as db:
        rows = db.execute("SELECT id FROM applications ORDER BY updated_at DESC,id DESC").fetchall()
        agents = db.execute("SELECT id,name,active,created_at FROM agents ORDER BY id").fetchall()
        events = db.execute("SELECT * FROM events ORDER BY id DESC LIMIT 100").fetchall()
        return {"demo": DEMO, "applications": [application_data(db, row["id"]) for row in rows],
                "agents": [dict(row) for row in agents], "events": [dict(row) for row in events]}


@app.post("/api/applications", status_code=201, dependencies=[Depends(owner_write)])
def create_application(body: Application):
    with database(write=True) as db:
        return insert(db, body, "Owner")


@app.patch("/api/applications/{app_id}", dependencies=[Depends(owner_write)])
def patch_application(app_id: int, body: Change):
    with database(write=True) as db:
        return change(db, app_id, body, "Owner")


@app.get("/api/applications/{app_id}/events", dependencies=[Depends(owner)])
def application_events(app_id: int):
    with database() as db:
        application_data(db, app_id)
        return [dict(row) for row in db.execute(
            "SELECT * FROM events WHERE app_id=? ORDER BY id DESC", (app_id,)
        )]


@app.post("/api/agents", status_code=201, dependencies=[Depends(owner_write)])
def create_agent(body: AgentName, response: Response):
    key = "desk_" + secrets.token_urlsafe(32)
    response.headers["Cache-Control"] = "no-store"
    with database(write=True) as db:
        try:
            row = db.execute("INSERT INTO agents(name,key_hash,created_at) VALUES (?,?,?)",
                             (body.name, digest(key), now()))
        except sqlite3.IntegrityError:
            raise HTTPException(409, "An agent with this name already exists.") from None
        return {"id": row.lastrowid, "name": body.name, "key": key}


@app.post("/api/agents/{agent_id}/rotate", dependencies=[Depends(owner_write)])
def rotate_agent(agent_id: int, response: Response):
    key = "desk_" + secrets.token_urlsafe(32)
    response.headers["Cache-Control"] = "no-store"
    with database(write=True) as db:
        row = db.execute("UPDATE agents SET key_hash=?,active=1 WHERE id=? RETURNING name",
                         (digest(key), agent_id)).fetchone()
        if row is None:
            raise HTTPException(404, "Agent not found.")
        return {"id": agent_id, "name": row["name"], "key": key}


@app.post("/api/agents/{agent_id}/revoke", dependencies=[Depends(owner_write)])
def revoke_agent(agent_id: int):
    with database(write=True) as db:
        if not db.execute("UPDATE agents SET active=0 WHERE id=?", (agent_id,)).rowcount:
            raise HTTPException(404, "Agent not found.")
    return {"id": agent_id, "active": False}


def agent_app_id(db, agent_id, external_id):
    row = db.execute("SELECT id FROM applications WHERE agent_id=? AND external_id=?",
                     (agent_id, external_id)).fetchone()
    if row is None:
        raise HTTPException(404, "Application not found.")
    return row["id"]


@app.get("/api/agent/applications")
def agent_applications(key: str = Depends(agent_key)):
    with database() as db:
        agent = agent_for(db, key)
        rows = db.execute("SELECT id FROM applications WHERE agent_id=? ORDER BY id DESC",
                          (agent["id"],)).fetchall()
        return [application_data(db, row["id"], agent["id"]) for row in rows]


@app.put("/api/agent/applications/{external_id}")
def report(external_id: EventId, body: Application, key: str = Depends(agent_key)):
    with database(write=True) as db:
        agent = agent_for(db, key)
        previous = db.execute(
            "SELECT id,fingerprint FROM applications WHERE agent_id=? AND external_id=?",
            (agent["id"], external_id),
        ).fetchone()
        if previous:
            if previous["fingerprint"] != fingerprint(body):
                raise HTTPException(409, "Use a different external ID for a different application.")
            return {"replayed": True, "application": application_data(db, previous["id"], agent["id"])}
        return {"replayed": False, "application": insert(db, body, agent["name"], agent["id"], external_id)}


@app.patch("/api/agent/applications/{external_id}")
def report_update(external_id: EventId, body: Change, key: str = Depends(agent_key)):
    if not body.request_id:
        raise HTTPException(422, "Supply a unique request_id for this update.")
    with database(write=True) as db:
        agent = agent_for(db, key)
        return change(db, agent_app_id(db, agent["id"], external_id), body, agent["name"], agent["id"])


def safe_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


@app.get("/api/export.csv", dependencies=[Depends(owner)])
def export_csv():
    fields = ("company", "role", "stage", "source", "arrangement", "location", "applied_on", "currency",
              "salary_min", "salary_max", "pay_period", "follow_up_on", "interview_at", "url", "summary")
    with database() as db:
        rows = db.execute("SELECT id FROM applications ORDER BY updated_at DESC,id DESC").fetchall()
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(fields)
        for row in rows:
            item = application_data(db, row["id"])
            writer.writerow([safe_cell(item[field]) for field in fields])
    return StreamingResponse(iter([buffer.getvalue()]), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": "attachment; filename=applications.csv",
                                      "Cache-Control": "no-store"})


def ical_text(value):
    return value.replace("\\", "\\\\").replace("\r", "").replace("\n", "\\n").replace(";", "\\;").replace(",", "\\,")


def fold_ical(line):
    parts, chunk, size = [], "", 0
    for char in line:
        width = len(char.encode())
        if size + width > 75:
            parts.append(chunk)
            chunk, size = " ", 1
        chunk += char
        size += width
    return "\r\n".join([*parts, chunk])


@app.get("/api/applications/{app_id}/interview.ics", dependencies=[Depends(owner)])
def interview_calendar(app_id: int):
    with database() as db:
        item = application_data(db, app_id)
    if not item["interview_at"]:
        raise HTTPException(404, "No interview time is saved.")
    dt = datetime.fromisoformat(item["interview_at"]).astimezone(timezone.utc)
    uid = digest(f"{item['id']}:{item['created_at']}") + "@application-desk"
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Application Desk//Interviews//EN",
        "BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}",
        f"DTSTART:{dt:%Y%m%dT%H%M%SZ}", "SUMMARY:" + ical_text(f"{item['company']} interview"),
        "DESCRIPTION:" + ical_text(item["role"]), "END:VEVENT", "END:VCALENDAR",
    ]
    return Response("\r\n".join(map(fold_ical, lines)) + "\r\n", media_type="text/calendar",
                    headers={"Content-Disposition": "attachment; filename=interview.ics",
                             "Cache-Control": "no-store"})
