# Daily Brief – Personalized News Summary

ECE:5230 Generative AI and Tools · Team 07 · Braden Miller, Eric Lucas, Julian Quintero

A personalized daily news + sports digest. Each morning the pipeline collects
articles and scores, clusters and ranks them against each user's profile,
summarizes them with citations, fact-checks every summary with a second model
from a different provider, and serves the result as a web page (with optional
audio).

## Pipeline

```
preferences form ──LLM──▶ profile.json
                                │
NewsAPI / Currents API / NewsData.io / sports APIs ──▶ collection ──▶ processing (dedupe, cluster, tag)
                                                 │
                                   ranking (embeddings + weights + feedback)
                                                 │
                                   summarizer (Claude Sonnet 5.5, cited)
                                                 │
                                   fact-check (OpenAI) ──fail──▶ review queue
                                                 │ pass
                                   digest (web UI) ──▶ TTS audio (optional)
                                                 │
                                   like / dislike ──▶ tomorrow's ranking
```

## Repo layout

| Path | What lives there | Owner |
|---|---|---|
| `app/collection/` | NewsAPI, Currents API, NewsData.io, sports score fetchers | Eric |
| `app/db.py`, `scripts/run_daily.py` | SQLite schema, scheduler entry point | Eric |
| `app/processing/` | Dedupe, story clustering, topic tagging | Braden |
| `app/ranking/` | Profile ↔ story relevance ranking + feedback | Braden |
| `app/summarize/` | Summarizer + fact-checker + review queue | Braden |
| `app/web/` | FastAPI app and templates | Braden |
| `app/preferences/` | Preference form → JSON profile (LLM) | Julian |
| `app/sports/` | Game recaps, YouTube highlight selection | Julian |
| `app/tts/` | Text-to-speech for the digest | Julian |
| `experiments/factcheck_feasibility/` | The 10-pair fact-check test from the proposal | Everyone |
| `tests/` | Pytest tests | Everyone |

Shared pieces: `app/config.py` (settings/env), `app/llm.py` (model clients),
`app/models.py` (data types passed between stages), `app/pipeline.py`
(the daily run that wires every stage together).

## Getting started

```bash
git clone <repo-url> && cd daily-brief
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python scripts/init_db.py          # creates data/daily_brief.db
python -m scripts.run_web          # http://127.0.0.1:8000
```

The development server watches only `app/` so installing dependencies in
`.venv` won't trigger a reload. The equivalent Uvicorn command is
`uvicorn app.web.main:app --reload --reload-dir app`.

### Weather

Weather is enabled by default and can be turned off in Preferences. Use a US city
and state (e.g. `Iowa City, IA`) for current conditions, a three-day forecast
and state alerts. A state alone gets alerts only. Refresh the brief to update
the snapshot and narration. Weather does not count toward the story limit.

In online mode the city and state are sent to [Open-Meteo](https://open-meteo.com/)
for geocoding and forecasts. Successful coordinates are cached in memory.
The free endpoint is for noncommercial use. Forecasts use local time, Fahrenheit
and mph, rounded for display. State alerts come from the
[National Weather Service](https://www.weather.gov/), grouped by event type.
Alerts can apply elsewhere in the state. Check NWS for current affected areas.
Neither service needs an API key. Offline mode skips both.

### News API administration

Set `ADMIN_PASSWORD` in the project-root `.env`, then restart the web server.
Open **Admin** at `/admin` and sign in with username `admin` and your chosen password.
Use HTTPS when serving the app beyond localhost.

Saving a NewsData.io, Currents API, or NewsAPI key updates `NEWSDATAIO_API_KEY`,
`CURRENTSAPI_API_KEY`, or `NEWSAPI_API_KEY` in that file. The web process needs write access, and the
daily worker must read the same file. Keys are stored in plaintext. For older
installations that only saved a key in SQLite, enter it once on the admin page.

Set `OFFLINE_MODE=0` and restart the server for live news. Save Preferences,
then click the run button on Today to generate and display the daily digest.

Admin also accepts OpenAI and Anthropic keys. For the full pipeline,
`FACTCHECK_MODEL` defaults to `gpt-4.1-mini`; override it in `.env` with a
Chat Completions model your OpenAI project can access and restart the worker.
Each daily run first collects a general page from each enabled provider. Next it
requests one page per provider per distinct saved topic, league or team across
all profiles. Team and league searches include the sports category. For regional coverage, enter a US state
(`Iowa` or `IA`), or a city, county, or region followed by a comma and state
(`Iowa City, IA` or `Eastern Iowa, IA`). Enable NewsData.io in Admin.
Each distinct state adds one NewsData.io query and each distinct area/state
pair adds one more. These searches match place names in article metadata;
small-town coverage depends on the publications indexed. For N distinct nonregional searches the base cost
is 1 + N news calls per provider on a successful run. SQLite caches successful
pages for the local calendar day, including empty results. Failed requests can
be retried. The web Run button shares this cache with the scheduled job.

Start the daily 6 AM local-time job with `python scripts/run_daily.py --schedule`
and keep the process running. ESPN supplies yesterday's final scores and
current standings for NFL, NBA, MLB and FBS football. Use official team names
in Preferences for matching. Sports stories use the same news providers,
summarization and fact-checking as the rest of the brief.
`NEWS_PROVIDERS` defaults to `newsapi,currentsapi,newsdataio`.
NewsData.io collects one page of top headlines using `category=top` and `datatype=news`.
For a topic-specific digest, replace `top` with a category such as `business`.

Run the daily pipeline once by hand:

```bash
python scripts/run_daily.py
```

To clear articles, cached provider results, briefs, and feedback while keeping your
preferences, run `python -m app.db reset --keep-preferences` from the project root.
For a full reset including user profiles, run `python -m app.db reset`. Run either
command between digest runs. API keys are stored separately in `.env`.

Run tests:

```bash
pytest
```

Every stage is a stub that returns placeholder data, so the whole pipeline
runs end to end from day one. Replace the `TODO`s in your area and the rest of
the system keeps working.

## Team conventions

- Branch per feature: `eric/apis`, `julian/tts`, etc. Open a PR into `main`.
- Never commit `.env` or anything in `data/`. Manage the news provider keys
  through Admin. Keep server credentials in deployment settings or a local `.env`.
- Stages talk to each other only through the types in `app/models.py`. If you
  need a new field, add it there in its own PR so everyone sees it.
- Model names live in `.env` / `app/config.py`, never hard-coded in a stage.

## Milestones

| Dates | Goal |
|---|---|
| Nov 2–8 | Repo + API keys, collection job storing articles, fact-check feasibility test |
| Nov 9–15 | Clustering, tagging, user preferences |
| Nov 16–22 | Summarizer with citations, fact-check stage, review queue |
| Nov 23–29 | Ranking with feedback, sports recaps, basic web UI |
| Nov 30–Dec 6 | Text-to-speech, full end-to-end daily run |
| Dec 7 | Final report and demo video |
