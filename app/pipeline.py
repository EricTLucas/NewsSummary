"""The daily run: wires every stage together. Shared file — keep it thin.

collect -> store -> cluster -> tag -> (per user) rank -> summarize -> fact-check
-> digest -> sports -> TTS -> save
"""
import json
import re
from datetime import date

from app import config
from app.collection import espn, store, weather
from app.collection.fetch_articles import fetch_articles
from app.collection.interests import league_code, profile_searches
from app.db import connect
from app.models import Article, Citation, Digest, DigestItem, FactCheckResult, FetchedArticle, Summary, UserProfile
from app.processing import cluster, tagging
from app.ranking.editorial import excluded_article, select_stories
from app.sports import highlights, recaps
from app.summarize import factcheck, prompts, summarizer
from app.tts import tts


def collect(profiles=()) -> list[Article]:
    searches = [search for profile in profiles for search in profile_searches(profile)]
    articles = fetch_articles(searches=searches, cache_daily=True)
    return store.save_articles(articles)


def summary_for_story(story, sources, profile):
    headline = re.findall(r"\w+", story.headline.casefold())

    def adds_text(text):
        text = re.sub(r"\[\+\d+ chars\]\s*$", "", text)
        words = re.findall(r"\w+", text.casefold())
        return bool(words and words != headline)

    if any(adds_text(text) for a in sources for text in (a.title, a.description, a.content)):
        summary = summarizer.summarize(story, sources, profile)
        if summary and summary.text.strip() != prompts.HEADLINE_ONLY:
            # A citation alone doesn't make a repeated headline informative.
            if adds_text(re.sub(r"\[\d+\]", "", summary.text)):
                return summary
    # The first source supplies the displayed headline.
    article = sources[0]
    citation = Citation(n=1, article_id=article.id or 0, url=article.url, title=article.title)
    return Summary(story_id=story.id, depth=profile.depth, text="", citations=[citation])


TEASER = re.compile(
    r"^(?:why|how|what|where|who|when|which)\b|\?|"
    r"\b(?:projections?|predictions?|previews?|power rankings|live scores?|live updates|"
    r"highlights|takeaways|results|forecasts?)\s*(?::|\||[-–—]\s|$)|"
    r"\b(?:projections|predictions|rankings|previews) (?:for|of)\b|"
    r"\byou (?:need (?:this|for|to know)|should know|won't want to miss)\b|"
    r"\b(?:here['’]s (?:why|how|what|who)|what to know|everything you need to know|"
    r"the reason (?:why|behind)|you won['’]t believe|find out|could be|may be)\b", re.I,
)


def summarize_and_check(story, sources, profile):
    """Summarize + fact-check one story, store it, and queue it for review if flagged."""
    summary = summary_for_story(story, sources, profile)
    if summary.text.strip() == prompts.OMIT_STORY or (
        not summary.text and (story.needs_detail or TEASER.search(story.headline.strip()))
    ):
        return None, FactCheckResult(passed=False)
    result = factcheck.check_summary(summary, sources) if summary.text else FactCheckResult(passed=True)
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO summaries (story_id, depth, text, citations_json, status) VALUES (?, ?, ?, ?, ?)",
            (story.id, summary.depth.value, summary.text,
             json.dumps([c.model_dump() for c in summary.citations]),
             "published" if result.passed else "review"),
        )
        summary_id = cur.lastrowid
    if not result.passed:
        factcheck.send_to_review(summary_id, result)
    return summary, result


def build_digest(profile: UserProfile, stories, articles_by_id, games, cache=None) -> Digest:
    digest = Digest(user_id=profile.user_id)
    # Users who share a story at the same depth share one summary + fact-check (saves API calls).
    cache = {} if cache is None else cache

    def checked_summary(story):
        key = (story.id, profile.depth)
        if key not in cache:
            sources = [articles_by_id[i] for i in story.article_ids if i in articles_by_id]
            cache[key] = summarize_and_check(story, sources, profile)
        return cache[key]

    selected = select_stories(stories, profile, articles_by_id, limit=profile.story_limit,
                              check_story=lambda story: checked_summary(story)[1].passed)
    for story in selected:
        summary, result = checked_summary(story)
        if not result.passed:
            continue  # flagged summaries are held back from the digest

        digest.items.append(DigestItem(story_id=story.id or 0, headline=story.headline,
                                       region=story.region, tags=story.tags,
                                       source_count=sum(i in articles_by_id for i in story.article_ids),
                                       summary=summary, factcheck=result))

    digest.games = recaps.relevant_games(games, profile)
    for game in digest.games:
        digest.game_recaps.append(recaps.recap(game))
        digest.highlights += highlights.find_highlights(game)

    if profile.weather:
        digest.weather = weather.fetch_weather(profile.location)
    if profile.audio:
        digest.audio_path = tts.synthesize(digest, speed=profile.tts_speed)
    return digest


def run_daily() -> list[Digest]:
    with connect() as conn:
        profiles = [UserProfile.model_validate_json(row["profile_json"]) for row in
                    conn.execute("SELECT profile_json FROM users ORDER BY id")]
    articles = collect(profiles)
    fetched_articles = [FetchedArticle.model_validate(a, from_attributes=True) for a in articles]
    articles_by_id = {a.id: a for a in articles if a.id}

    news = [a for a in articles if not excluded_article(a)]
    stories = tagging.tag(cluster.cluster(news), articles_by_id)
    with connect() as conn:
        for s in stories:
            cur = conn.execute("INSERT INTO stories (headline, tags_json, region, run_date) VALUES (?, ?, ?, ?)",
                               (s.headline, json.dumps(s.tags), s.region, date.today().isoformat()))
            s.id = cur.lastrowid
            conn.executemany("INSERT OR IGNORE INTO story_articles VALUES (?, ?)",
                             [(s.id, aid) for aid in s.article_ids])

    followed = {league_code(name) for p in profiles for name in p.leagues}
    # Team preferences are free text, so search all supported leagues for team-only follows.
    leagues = [league for league in config.SPORTS_LEAGUES
               if league in followed or any(p.teams for p in profiles)]
    games = [game for league in leagues for game in espn.fetch_scores(league)]

    digests, cache = [], {}
    for profile in profiles:
        uid = profile.user_id
        digest = build_digest(profile, stories, articles_by_id, games, cache)
        digest.fetched_articles = fetched_articles
        with connect() as conn:
            conn.execute("INSERT INTO digests (user_id, digest_json) VALUES (?, ?)",
                         (uid, digest.model_dump_json()))
        digests.append(digest)
    return digests
