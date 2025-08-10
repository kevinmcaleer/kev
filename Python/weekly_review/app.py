# app.py
# A tiny, single-file FastAPI app for Weekly Reviews (SQLite + SQLModel + vanilla JS UI)
# Run:  
#   pip install fastapi uvicorn sqlmodel python-multipart
#   uvicorn app:app --reload
# Then open http://127.0.0.1:8000/

from __future__ import annotations
from typing import Optional, List, Dict, Any
from datetime import date, datetime, timedelta
import json
import csv
import io

from fastapi import FastAPI, HTTPException, Depends, Path
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlmodel import SQLModel, Field, Session, create_engine, select, Column, Text

# --------------------
# Database setup
# --------------------
DATABASE_URL = "sqlite:///weekly.db"
engine = create_engine(DATABASE_URL, echo=False, connect_args={"check_same_thread": False})


class Review(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    week_start: date = Field(index=True, description="The Monday of the review week")

    # Free-text sections
    wins: str = Field(default="", sa_column=Column(Text))
    challenges: str = Field(default="", sa_column=Column(Text))
    lessons: str = Field(default="", sa_column=Column(Text))
    gratitude: str = Field(default="", sa_column=Column(Text))
    notes: str = Field(default="", sa_column=Column(Text))

    # JSON stored as TEXT for SQLite simplicity
    priorities_json: str = Field(default="[]", sa_column=Column(Text))  # List[str]
    metrics_json: str = Field(default="{}", sa_column=Column(Text))     # Dict[str, float]
    tags_json: str = Field(default="[]", sa_column=Column(Text))        # List[str]

    # Simple scalars
    mood: Optional[int] = Field(default=None, description="1-10")
    energy: Optional[int] = Field(default=None, description="1-10")

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow, sa_column_kwargs={"onupdate": datetime.utcnow})

    # Helper converters
    @property
    def priorities(self) -> List[str]:
        try:
            return json.loads(self.priorities_json or "[]")
        except Exception:
            return []

    @priorities.setter
    def priorities(self, value: List[str]):
        self.priorities_json = json.dumps(value or [])

    @property
    def metrics(self) -> Dict[str, float]:
        try:
            return json.loads(self.metrics_json or "{}")
        except Exception:
            return {}

    @metrics.setter
    def metrics(self, value: Dict[str, float]):
        self.metrics_json = json.dumps(value or {})

    @property
    def tags(self) -> List[str]:
        try:
            return json.loads(self.tags_json or "[]")
        except Exception:
            return []

    @tags.setter
    def tags(self, value: List[str]):
        self.tags_json = json.dumps(value or [])


class ReviewIn(SQLModel):
    week_start: date
    wins: Optional[str] = ""
    challenges: Optional[str] = ""
    lessons: Optional[str] = ""
    gratitude: Optional[str] = ""
    notes: Optional[str] = ""
    priorities: Optional[List[str]] = []
    metrics: Optional[Dict[str, float]] = {}
    tags: Optional[List[str]] = []
    mood: Optional[int] = None
    energy: Optional[int] = None


class ReviewOut(ReviewIn):
    id: int
    created_at: datetime
    updated_at: datetime


# Dependency: DB session

def get_session():
    with Session(engine) as session:
        yield session


def monday_of(d: date) -> date:
    return d - timedelta(days=d.weekday())  # Monday = 0


# --------------------
# App setup
# --------------------
app = FastAPI(title="Weekly Review")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def on_startup():
    SQLModel.metadata.create_all(engine)


# --------------------
# API routes
# --------------------
@app.get("/api/reviews", response_model=List[ReviewOut])
def list_reviews(session: Session = Depends(get_session)):
    reviews = session.exec(select(Review).order_by(Review.week_start.desc())).all()
    return [to_out(r) for r in reviews]


@app.get("/api/reviews/{review_id}", response_model=ReviewOut)
def get_review(review_id: int = Path(..., gt=0), session: Session = Depends(get_session)):
    r = session.get(Review, review_id)
    if not r:
        raise HTTPException(status_code=404, detail="Not found")
    return to_out(r)


@app.get("/api/reviews/week/{week_start}", response_model=ReviewOut)
def get_review_by_week(week_start: date, session: Session = Depends(get_session)):
    week = monday_of(week_start)
    r = session.exec(select(Review).where(Review.week_start == week)).first()
    if not r:
        raise HTTPException(status_code=404, detail="No review for that week")
    return to_out(r)


@app.post("/api/reviews", response_model=ReviewOut)
def create_review(payload: ReviewIn, session: Session = Depends(get_session)):
    wk = monday_of(payload.week_start)
    # Upsert-by-week behavior: if exists, update instead of duplicate
    existing = session.exec(select(Review).where(Review.week_start == wk)).first()
    if existing:
        apply_in(existing, payload)
        existing.updated_at = datetime.utcnow()
        session.add(existing)
        session.commit()
        session.refresh(existing)
        return to_out(existing)

    r = Review(week_start=wk)
    apply_in(r, payload)
    session.add(r)
    session.commit()
    session.refresh(r)
    return to_out(r)


@app.put("/api/reviews/{review_id}", response_model=ReviewOut)
def update_review(review_id: int, payload: ReviewIn, session: Session = Depends(get_session)):
    r = session.get(Review, review_id)
    if not r:
        raise HTTPException(status_code=404, detail="Not found")
    apply_in(r, payload)
    r.week_start = monday_of(payload.week_start)
    r.updated_at = datetime.utcnow()
    session.add(r)
    session.commit()
    session.refresh(r)
    return to_out(r)


@app.patch("/api/reviews/{review_id}", response_model=ReviewOut)
def patch_review(review_id: int, payload: Dict[str, Any], session: Session = Depends(get_session)):
    r = session.get(Review, review_id)
    if not r:
        raise HTTPException(status_code=404, detail="Not found")

    # Minimal partial-update: only known fields
    if "week_start" in payload and payload["week_start"]:
        r.week_start = monday_of(date.fromisoformat(payload["week_start"]))

    for field in ["wins", "challenges", "lessons", "gratitude", "notes"]:
        if field in payload and payload[field] is not None:
            setattr(r, field, str(payload[field]))

    if "priorities" in payload and payload["priorities"] is not None:
        r.priorities = list(payload["priorities"])  # type: ignore
    if "metrics" in payload and payload["metrics"] is not None:
        r.metrics = dict(payload["metrics"])  # type: ignore
    if "tags" in payload and payload["tags"] is not None:
        r.tags = list(payload["tags"])  # type: ignore

    for field in ["mood", "energy"]:
        if field in payload:
            val = payload[field]
            setattr(r, field, int(val) if val is not None else None)

    r.updated_at = datetime.utcnow()
    session.add(r)
    session.commit()
    session.refresh(r)
    return to_out(r)


@app.delete("/api/reviews/{review_id}")
def delete_review(review_id: int, session: Session = Depends(get_session)):
    r = session.get(Review, review_id)
    if not r:
        raise HTTPException(status_code=404, detail="Not found")
    session.delete(r)
    session.commit()
    return {"ok": True}


@app.get("/api/export/csv")
def export_csv(session: Session = Depends(get_session)):
    rows = session.exec(select(Review).order_by(Review.week_start)).all()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "id","week_start","wins","challenges","lessons","gratitude","notes",
        "priorities","metrics","tags","mood","energy","created_at","updated_at"
    ])
    for r in rows:
        writer.writerow([
            r.id, r.week_start.isoformat(), r.wins, r.challenges, r.lessons, r.gratitude, r.notes,
            json.dumps(r.priorities), json.dumps(r.metrics), json.dumps(r.tags), r.mood or "", r.energy or "",
            r.created_at.isoformat(), r.updated_at.isoformat()
        ])
    data = buf.getvalue().encode()
    return StreamingResponse(io.BytesIO(data), media_type="text/csv", headers={
        "Content-Disposition": "attachment; filename=weekly_reviews.csv"
    })


# --------------------
# Helper mappers
# --------------------

def apply_in(r: Review, payload: ReviewIn) -> None:
    r.wins = payload.wins or ""
    r.challenges = payload.challenges or ""
    r.lessons = payload.lessons or ""
    r.gratitude = payload.gratitude or ""
    r.notes = payload.notes or ""
    r.priorities = list(payload.priorities or [])
    r.metrics = dict(payload.metrics or {})
    r.tags = list(payload.tags or [])
    r.mood = payload.mood
    r.energy = payload.energy


def to_out(r: Review) -> ReviewOut:
    return ReviewOut(
        id=r.id or 0,
        week_start=r.week_start,
        wins=r.wins,
        challenges=r.challenges,
        lessons=r.lessons,
        gratitude=r.gratitude,
        notes=r.notes,
        priorities=r.priorities,
        metrics=r.metrics,
        tags=r.tags,
        mood=r.mood,
        energy=r.energy,
        created_at=r.created_at,
        updated_at=r.updated_at,
    )


# --------------------
# Minimal UI (vanilla JS)
# --------------------
INDEX_HTML = """
<!doctype html>
<html lang=\"en\">
<head>
  <meta charset=\"utf-8\" />
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\" />
  <title>Weekly Review</title>
  <style>
    :root { --gap: 14px; }
    body { font-family: system-ui, -apple-system, Segoe UI, Roboto, Arial, sans-serif; margin: 0; }
    header { padding: 16px 20px; border-bottom: 1px solid #eee; display:flex; align-items:center; justify-content:space-between; }
    .wrap { display: grid; grid-template-columns: 280px 1fr; gap: var(--gap); padding: var(--gap); }
    aside { border-right: 1px solid #eee; padding-right: var(--gap); }
    .week-item { padding: 8px 10px; border-radius: 10px; cursor: pointer; }
    .week-item:hover { background: #f6f6f6; }
    .week-item.active { background: #e8f0ff; }
    label { font-weight: 600; margin-top: 12px; display:block; }
    textarea { width: 100%; min-height: 90px; padding: 10px; border-radius: 10px; border: 1px solid #ddd; }
    input[type=date], input[type=range], input[type=text] { padding: 8px; border: 1px solid #ddd; border-radius: 10px; }
    .row { display:grid; grid-template-columns: repeat(2, minmax(0,1fr)); gap: var(--gap); }
    .muted { color: #666; font-size: 12px; }
    .pill { display:inline-block; padding: 6px 10px; background:#f2f2f2; border-radius: 999px; margin: 2px 6px 2px 0; }
    .bar { display:flex; gap: 8px; align-items:center; }
    button { padding: 10px 14px; border: 0; border-radius: 10px; cursor: pointer; }
    .primary { background: #2563eb; color: white; }
    .ghost { background: white; border: 1px solid #ddd; }
    footer { padding: 10px 20px; border-top: 1px solid #eee; display:flex; justify-content:space-between; align-items:center; }
    .hint { font-size:12px; color:#666; }
  </style>
</head>
<body>
  <header>
    <h2>Weekly Review</h2>
    <div class=\"bar\">
      <button class=\"ghost\" onclick=\"exportCSV()\">Export CSV</button>
      <button class=\"primary\" onclick=\"saveReview()\">Save</button>
    </div>
  </header>
  <div class=\"wrap\">
    <aside>
      <div class=\"bar\" style=\"margin-bottom:10px\">
        <input type=\"date\" id=\"weekStart\" />
        <button class=\"ghost\" onclick=\"loadWeek()\">Load</button>
      </div>
      <div id=\"weeks\"></div>
    </aside>
    <main>
      <div class=\"row\">
        <div>
          <label for=\"wins\">Wins</label>
          <textarea id=\"wins\" placeholder=\"What went well?\"></textarea>
        </div>
        <div>
          <label for=\"challenges\">Challenges</label>
          <textarea id=\"challenges\" placeholder=\"What was hard?\"></textarea>
        </div>
      </div>
      <div class=\"row\" style=\"margin-top: var(--gap)\">
        <div>
          <label for=\"lessons\">Lessons</label>
          <textarea id=\"lessons\" placeholder=\"What did you learn?\"></textarea>
        </div>
        <div>
          <label for=\"gratitude\">Gratitude</label>
          <textarea id=\"gratitude\" placeholder=\"Who/what are you grateful for?\"></textarea>
        </div>
      </div>
      <label style=\"margin-top: var(--gap)\" for=\"priorities\">Top 3 Priorities (next week, one per line)</label>
      <textarea id=\"priorities\" placeholder=\"1) …\n2) …\n3) …\"></textarea>

      <div class=\"row\" style=\"margin-top: var(--gap)\">
        <div>
          <label for=\"mood\">Mood <span id=\"moodVal\" class=\"muted\"></span></label>
          <input id=\"mood\" type=\"range\" min=\"1\" max=\"10\" value=\"5\" oninput=\"moodVal.textContent=this.value\">
        </div>
        <div>
          <label for=\"energy\">Energy <span id=\"energyVal\" class=\"muted\"></span></label>
          <input id=\"energy\" type=\"range\" min=\"1\" max=\"10\" value=\"5\" oninput=\"energyVal.textContent=this.value\">
        </div>
      </div>

      <label style=\"margin-top: var(--gap)\" for=\"notes\">Notes</label>
      <textarea id=\"notes\" placeholder=\"Any other reflections, time audit, or follow-ups…\"></textarea>

      <div style=\"margin-top: var(--gap)\">
        <label for=\"tags\">Tags (comma separated)</label>
        <input id=\"tags\" type=\"text\" placeholder=\"work, health, side-projects\" />
      </div>
    </main>
  </div>
  <footer>
    <div class=\"hint\">Tip: pick the Monday for the week you’re reviewing. Existing weeks auto-update on save.</div>
    <div id=\"status\" class=\"muted\"></div>
  </footer>

<script>
  const weeksEl = document.getElementById('weeks');
  const statusEl = document.getElementById('status');
  const weekStartInput = document.getElementById('weekStart');

  const winsEl = document.getElementById('wins');
  const challengesEl = document.getElementById('challenges');
  const lessonsEl = document.getElementById('lessons');
  const gratitudeEl = document.getElementById('gratitude');
  const prioritiesEl = document.getElementById('priorities');
  const notesEl = document.getElementById('notes');
  const tagsEl = document.getElementById('tags');
  const moodEl = document.getElementById('mood');
  const energyEl = document.getElementById('energy');
  const moodVal = document.getElementById('moodVal');
  const energyVal = document.getElementById('energyVal');

  let currentId = null;

  function mondayOf(d) {
    const day = d.getDay(); // 0=Sun..6=Sat
    const diff = (day === 0 ? -6 : 1) - day; // move to Monday
    const m = new Date(d);
    m.setDate(d.getDate() + diff);
    m.setHours(0,0,0,0);
    return m;
  }

  function toISO(d) {
    return d.toISOString().slice(0,10);
  }

  function setStatus(msg) {
    statusEl.textContent = msg;
    setTimeout(() => { if (statusEl.textContent === msg) statusEl.textContent = ''; }, 3000);
  }

  function clearForm() {
    currentId = null;
    winsEl.value = '';
    challengesEl.value = '';
    lessonsEl.value = '';
    gratitudeEl.value = '';
    prioritiesEl.value = '';
    notesEl.value = '';
    tagsEl.value = '';
    moodEl.value = 5; moodVal.textContent = '5';
    energyEl.value = 5; energyVal.textContent = '5';
  }

  function fillForm(r) {
    currentId = r.id;
    weekStartInput.value = r.week_start;
    winsEl.value = r.wins || '';
    challengesEl.value = r.challenges || '';
    lessonsEl.value = r.lessons || '';
    gratitudeEl.value = r.gratitude || '';
    prioritiesEl.value = (r.priorities || []).join('\n');
    notesEl.value = r.notes || '';
    tagsEl.value = (r.tags || []).join(', ');
    if (r.mood) { moodEl.value = r.mood; moodVal.textContent = r.mood; }
    if (r.energy) { energyEl.value = r.energy; energyVal.textContent = r.energy; }
    highlightActiveWeek(r.week_start);
  }

  function readForm() {
    const week = weekStartInput.value;
    return {
      week_start: week,
      wins: winsEl.value,
      challenges: challengesEl.value,
      lessons: lessonsEl.value,
      gratitude: gratitudeEl.value,
      notes: notesEl.value,
      priorities: prioritiesEl.value.split('\n').map(x => x.trim()).filter(Boolean).slice(0, 10),
      tags: tagsEl.value.split(',').map(x => x.trim()).filter(Boolean).slice(0, 20),
      metrics: {},
      mood: parseInt(moodEl.value),
      energy: parseInt(energyEl.value),
    };
  }

  function highlightActiveWeek(iso) {
    document.querySelectorAll('.week-item').forEach(el => {
      if (el.dataset.iso === iso) el.classList.add('active'); else el.classList.remove('active');
    });
  }

  async function refreshWeeks() {
    const res = await fetch('/api/reviews');
    const data = await res.json();
    weeksEl.innerHTML = '';
    data.forEach(r => {
      const div = document.createElement('div');
      div.className = 'week-item';
      div.dataset.iso = r.week_start;
      div.textContent = `Week of ${r.week_start}`;
      div.onclick = () => { fillForm(r); };
      weeksEl.appendChild(div);
    });
  }

  async function loadWeek() {
    const iso = weekStartInput.value;
    if (!iso) return;
    try {
      const res = await fetch(`/api/reviews/week/${iso}`);
      if (!res.ok) throw new Error('not found');
      const r = await res.json();
      fillForm(r);
      setStatus('Loaded.');
    } catch (e) {
      clearForm();
      setStatus('No review yet for that week — start one!');
    }
  }

  async function saveReview() {
    const payload = readForm();
    const method = currentId ? 'PUT' : 'POST';
    const url = currentId ? `/api/reviews/${currentId}` : '/api/reviews';
    const res = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
    if (!res.ok) { setStatus('Save failed'); return; }
    const r = await res.json();
    fillForm(r);
    await refreshWeeks();
    setStatus('Saved!');
  }

  async function exportCSV() {
    const res = await fetch('/api/export/csv');
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = 'weekly_reviews.csv'; a.click();
    URL.revokeObjectURL(url);
  }

  // Initialize page
  (async function init() {
    const today = new Date();
    const monday = mondayOf(today);
    weekStartInput.value = toISO(monday);
    await refreshWeeks();
    await loadWeek();
    moodVal.textContent = moodEl.value; energyVal.textContent = energyEl.value;
  })();
</script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse(INDEX_HTML)
