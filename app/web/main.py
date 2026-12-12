"""FastAPI app. Run with python -m scripts.run_web."""
import json
import re
from urllib.parse import urlsplit
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from anthropic import AuthenticationError as AnthropicAuthError
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
from openai import AuthenticationError as OpenAIAuthError

from app import config, llm, pipeline
from app.collection.interests import league_code, normalized
from app.db import connect, init_db
from app.models import Citation, Depth, Digest, DigestItem, UserProfile
from app.preferences.profile import build_profile, load_profile, save_profile
from app.processing.headlines import clean_headline
from app.web import admin
from app.web.admin import router as admin_router

HERE = Path(__file__).parent


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Daily Brief", lifespan=lifespan)
app.include_router(admin_router)
templates = Jinja2Templates(directory=HERE / "templates")
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
(config.ROOT / "audio").mkdir(exist_ok=True)
app.mount("/audio", StaticFiles(directory=config.ROOT / "audio"), name="audio")

# Single demo user until auth is added.
USER_ID = 1


# ---------- template helpers ----------

_CITE = re.compile(r"((?:\[\d+\])+)")


def cite_links(text: str, citations) -> Markup:
    """Escape summary text and turn [1][3] markers into small linked source numbers."""
    by_n = {(c.n or i): c for i, c in enumerate(citations, start=1)}
    out = []
    for part in _CITE.split(text or ""):
        if not _CITE.fullmatch(part):
            out.append(part)
            continue
        if out:  # attach the marker to the preceding word: "market[1]" not "market [1]"
            out[-1] = out[-1].rstrip()
        links = []
        for n in re.findall(r"\d+", part):
            c = by_n.get(int(n))
            links.append(f'<a href="{escape(c.url)}" target="_blank" rel="noopener" title="{escape(c.title)}">{n}</a>'
                         if c else n)
        out.append(Markup(f'<sup class="cite">{"".join(links)}</sup>'))
    return Markup("".join(p if isinstance(p, Markup) else str(escape(p)) for p in out))


def why_label(item: DigestItem) -> str:
    """Plain-language reason a story is in the brief, from its tags and region."""
    for t in item.tags:
        if t.startswith("local:"):
            return t.removeprefix("local:").split(",")[0].title()
        if t.startswith("state:"):
            return t.removeprefix("state:").title()
    topics = [t for t in item.tags if ":" not in t]
    named = [t for t in topics if t not in ("sports", "nation", "other", "top", "general", "breaking")]
    if named:
        return named[0].upper() if named[0] in {"nba", "nfl", "mlb", "ncaafb", "ai"} else named[0].title()
    if "sports" in topics:
        return "Sports"
    return {"international": "World", "national": "National"}.get(item.region, "")


def is_sports(item: DigestItem) -> bool:
    return "sports" in item.tags


def is_local(item: DigestItem) -> bool:
    return item.region in ("local", "state")


def pending_reviews() -> int:
    with connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM review_queue WHERE resolved = 0").fetchone()[0]


def reading_minutes(digest: Digest) -> int:
    words = sum(len(i.summary.text.split()) for i in digest.items)
    return max(1, round(words / 230))


def publisher_host(url: str) -> str:
    try:
        parts = urlsplit(url)
        if parts.scheme in ("https", "http") and parts.hostname:
            return parts.hostname.removeprefix("www.")
    except ValueError:
        pass
    return ""


templates.env.filters["cite_links"] = cite_links
templates.env.filters["clean_headline"] = clean_headline
templates.env.filters["publisher_host"] = publisher_host
templates.env.filters["why"] = why_label
templates.env.globals["pending_reviews"] = pending_reviews


def asset_version(name: str) -> int:
    """Changes whenever a static file changes, so browsers never keep a stale copy."""
    try:
        return int((HERE / "static" / name).stat().st_mtime)
    except OSError:
        return 0


templates.env.globals["asset_version"] = asset_version
admin.templates.env.globals["asset_version"] = asset_version
admin.templates.env.globals["pending_reviews"] = pending_reviews  # admin pages share base.html


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return brief_page(request)


def brief_page(request: Request, *, provider=None, error=None):
    if not load_profile(USER_ID):
        return RedirectResponse("/preferences")
    with connect() as conn:
        row = conn.execute("SELECT digest_json FROM digests WHERE user_id = ? ORDER BY id DESC LIMIT 1",
                           (USER_ID,)).fetchone()
    digest = Digest.model_validate_json(row["digest_json"]) if row else None
    sections, votes, minutes = [], {}, 0
    if digest:
        items = digest.items
        sports = [i for i in items if is_sports(i)]
        local = [i for i in items if is_local(i) and not is_sports(i)]
        top = [i for i in items if i not in sports and i not in local]
        sections = [(name, group) for name, group in
                    (("Top stories", top), ("Near you", local), ("Sports", sports)) if group]
        minutes = reading_minutes(digest)
        with connect() as conn:
            votes = {r["story_id"]: r["value"] for r in conn.execute(
                "SELECT story_id, value FROM feedback WHERE user_id = ? ORDER BY id", (USER_ID,))}
    return templates.TemplateResponse(request, "index.html", {
        "digest": digest, "sections": sections, "votes": votes, "minutes": minutes,
        "offline": config.OFFLINE_MODE, "key_provider": provider, "run_error": error,
    }, status_code=503 if error else 200)


TOPIC_OPTIONS = {name.lower(): name for name in (
    "World", "Politics", "Business", "Technology", "Science", "Health",
    "Entertainment", "Gaming", "Cybersecurity", "AI", "Climate", "Sports",
)}
LEAGUE_OPTIONS = {"nfl": "NFL", "nba": "NBA", "mlb": "MLB", "nhl": "NHL",
                  "ncaafb": "College football", "college basketball": "College basketball",
                  "wnba": "WNBA", "mls": "MLS", "premier league": "Premier League"}


def preference_values(entries, key=normalized):
    """Combine checkbox values and comma-separated additions, preserving custom spelling."""
    if isinstance(entries, str):
        entries = [entries]
    values = {}
    for entry in entries:
        for value in entry.split(","):
            if value.strip():
                values.setdefault(key(value), value.strip())
    return values


@app.get("/preferences", response_class=HTMLResponse)
def preferences_form(request: Request):
    profile = load_profile(USER_ID)
    return templates.TemplateResponse(request, "preferences.html", {
        "profile": profile, "default_limit": config.STORIES_PER_DIGEST, "max_limit": config.MAX_STORIES,
        "topic_options": TOPIC_OPTIONS, "league_options": LEAGUE_OPTIONS,
        "topics": preference_values(profile.topics if profile else []),
        "leagues": preference_values(profile.leagues if profile else [], league_code),
    })


@app.post("/preferences")
def preferences_submit(location: str = Form(""), teams: str = Form(""),
                       leagues: list[str] = Form([]), topics: list[str] = Form([]),
                       depth: Depth = Form(Depth.standard),
                       leaning: str = Form("balanced"), audio: bool = Form(False),
                       weather: bool = Form(False),
                       story_limit: Annotated[int | None, Form(ge=1, le=config.MAX_STORIES)] = None,
                       tts_speed: Annotated[float, Form(ge=0.75, le=2.0)] = 1.0):
    answers = {"location": location, "teams": list(preference_values([teams]).values()),
               "leagues": list(preference_values(leagues, league_code).values()),
               "topics": list(preference_values(topics).values()),
               "depth": depth, "leaning": leaning, "audio": audio}
    profile = build_profile(USER_ID, answers)
    # Explicit choices bypass the model's profile normalization.
    profile.location = location.strip()
    profile.topics = answers["topics"]
    profile.leagues = answers["leagues"]
    profile.depth = depth
    profile.weather = weather
    profile.audio = audio
    profile.leaning = leaning if leaning in ("left", "right") else "balanced"
    profile.story_limit = story_limit
    profile.tts_speed = tts_speed
    save_profile(profile)
    return RedirectResponse("/", status_code=303)


@app.post("/feedback")
def feedback(request: Request, story_id: int = Form(...), value: int = Form(...)):
    """One vote per story: +1 more like this, -1 less like this, 0 clears the vote."""
    value = (value > 0) - (value < 0)
    with connect() as conn:
        conn.execute("DELETE FROM feedback WHERE user_id = ? AND story_id = ?", (USER_ID, story_id))
        if value:
            conn.execute("INSERT INTO feedback (user_id, story_id, value) VALUES (?, ?, ?)",
                         (USER_ID, story_id, value))
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"story_id": story_id, "value": value})
    return RedirectResponse("/", status_code=303)


@app.post("/run")
def run_now(request: Request):
    try:
        pipeline.run_daily()
    except llm.MissingModelKey as exc:
        return brief_page(request, provider=exc.provider, error=str(exc))
    except OpenAIAuthError as exc:
        code = exc.code
        if isinstance(exc.body, dict) and isinstance(exc.body.get("error"), dict):
            code = exc.body["error"].get("code", code)
        message = ("The OpenAI API key has expired." if code == "expired_secret_key"
                   else "OpenAI rejected its API key.")
        return brief_page(request, provider="openai", error=message)
    except AnthropicAuthError:
        return brief_page(request, provider="anthropic", error="Anthropic rejected its API key.")
    return RedirectResponse("/", status_code=303)


@app.get("/review", response_class=HTMLResponse)
def review_queue(request: Request):
    with connect() as conn:
        rows = conn.execute(
            """SELECT r.id, r.unsupported_json, s.text, s.story_id, s.citations_json, st.headline
               FROM review_queue r JOIN summaries s ON s.id = r.summary_id
               LEFT JOIN stories st ON st.id = s.story_id
               WHERE r.resolved = 0 ORDER BY r.id""").fetchall()
    items = [{"id": r["id"], "text": r["text"], "story_id": r["story_id"],
              "headline": r["headline"] or "Untitled story",
              "citations": [Citation(**c) for c in json.loads(r["citations_json"] or "[]")],
              "claims": json.loads(r["unsupported_json"])} for r in rows]
    return templates.TemplateResponse(request, "review.html", {"items": items})


@app.post("/review/{item_id}")
def resolve(item_id: int, action: str = Form(...), note: str = Form("")):
    status = "published" if action == "approve" else "rejected"
    with connect() as conn:
        conn.execute("UPDATE review_queue SET resolved = 1, reviewer_note = ? WHERE id = ?", (note, item_id))
        conn.execute("""UPDATE summaries SET status = ?
                        WHERE id = (SELECT summary_id FROM review_queue WHERE id = ?)""", (status, item_id))
    return RedirectResponse("/review", status_code=303)
