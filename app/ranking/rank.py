"""Rank stories for one user. Owner: Braden.

score = newsworthiness weight + article type adjustment
      + W_MATCH    * (# of the user's interests the story was collected for / matches)
      + W_SIM      * cosine(profile text, story text)          (TF-IDF)
      + W_COVERAGE * log(1 + # of outlets covering the story)  (importance)
      + W_FEEDBACK * learned preference for the story's tags   (likes/dislikes)

Stories collected only for someone else's interests are skipped. A per-tag
cap keeps one topic from taking over the whole digest.
"""
import json
import math
import re
from urllib.parse import urlsplit

from sklearn.metrics.pairwise import cosine_similarity

from app import config
from app.collection.interests import SOURCE_GROUPS, normalized, profile_searches
from app.db import connect
from app.models import RankedStory, Story, UserProfile
from app.processing.text import vectorizer
from app.ranking.signals import ADJUSTMENTS, labels

W_IMPORTANCE = 0.6
W_MATCH = 1.5
W_SIM = 1.5
W_COVERAGE = 0.5
W_FEEDBACK = 1.0
MAX_PER_TAG_FRACTION = 0.4
FEEDBACK_DAYS = 30


def profile_tags(profile: UserProfile) -> set[str]:
    tags = {s.tag for s in profile_searches(profile)}
    tags |= {normalized(t) for t in profile.topics}
    return tags


def profile_text(profile: UserProfile) -> str:
    return " ".join([*profile.topics, *profile.teams, *profile.leagues, profile.location])


def feedback_weights(user_id: int) -> dict[str, float]:
    """Per-tag preference in [-1, 1] from the user's recent likes/dislikes."""
    totals: dict[str, list[int]] = {}
    with connect() as conn:
        rows = conn.execute(
            f"""SELECT f.value, s.tags_json FROM feedback f JOIN stories s ON s.id = f.story_id
                WHERE f.user_id = ? AND f.created_at >= datetime('now', '-{FEEDBACK_DAYS} days')""",
            (user_id,),
        ).fetchall()
    for row in rows:
        for t in json.loads(row["tags_json"] or "[]"):
            score, count = totals.get(t, [0, 0])
            totals[t] = [score + row["value"], count + 1]
    # +2 in the denominator so one click nudges rather than dominates.
    return {t: score / (count + 2) for t, (score, count) in totals.items()}


def article_url(article):
    try:
        return urlsplit(article.url)
    except ValueError:
        return urlsplit("")


def source_preference(story, profile, articles_by_id):
    if not articles_by_id or "politics" not in story.tags or profile.leaning not in SOURCE_GROUPS:
        return 0.0
    groups = set()
    for i in story.article_ids:
        if i not in articles_by_id:
            continue
        host = article_url(articles_by_id[i]).hostname or ""
        for side, domains in SOURCE_GROUPS.items():
            if any(host == domain or host.endswith("." + domain) for domain in domains):
                groups.add(side)
    if len(groups) != 1:
        return 0.0
    return 3.0 if profile.leaning in groups else -2.0


def independent_sources(sources):
    """Estimate distinct reporting from publisher hosts and overlapping copy."""
    hosts, reports = set(), []
    for article in sources:
        host = (article_url(article).hostname or "").removeprefix("www.")
        title = re.split(r"\s+[-|–—]\s+", article.title, maxsplit=1)[0]
        words = set(re.findall(r"\w+", title.casefold()))
        description = set(re.findall(r"\w+", article.description.casefold()))
        if not host or host in hosts:
            continue
        duplicate = any(
            (bool(words) and len(words & other) >= 0.85 * len(words | other))
            or (len(description) >= 8 and len(description & body) >= 0.85 * len(description | body))
            for other, body in reports
        )
        if not duplicate:
            hosts.add(host)
            reports.append((words, description))
    return len(reports)


def editorial_score(story, articles_by_id=None):
    kind, importance = labels(story)
    count = len(story.article_ids)
    if articles_by_id is not None:
        count = independent_sources(articles_by_id[i] for i in story.article_ids if i in articles_by_id)
    return W_IMPORTANCE * importance + ADJUSTMENTS[kind] + W_COVERAGE * math.log1p(count)


def score_candidates(stories, profile, articles_by_id=None):
    wanted = profile_tags(profile)
    candidates = [s for s in stories if not s.missing_key_fact and (s.general or wanted & set(s.tags))]
    if not candidates:
        return []

    texts = [f"{s.headline} {' '.join(s.tags)}" for s in candidates]
    query = profile_text(profile)
    if query.strip():
        vec = vectorizer().fit(texts + [query])
        sims = cosine_similarity(vec.transform([query]), vec.transform(texts)).ravel()
    else:
        sims = [0.0] * len(candidates)

    prefs = feedback_weights(profile.user_id)

    ranked = []
    for s, sim in zip(candidates, sims):
        matches = len(wanted & set(s.tags))
        fb = [prefs[t] for t in s.tags if t in prefs]
        score = (editorial_score(s, articles_by_id)
                 + source_preference(s, profile, articles_by_id)
                 + W_MATCH * min(matches, 2)
                 + W_SIM * float(sim)
                 + W_FEEDBACK * (sum(fb) / len(fb) if fb else 0.0))
        ranked.append(RankedStory(story=s, score=round(score, 4)))
    ranked.sort(key=lambda r: r.score, reverse=True)
    return ranked


def rank(stories: list[Story], profile: UserProfile,
         limit: int = config.STORIES_PER_DIGEST, *, articles_by_id=None) -> list[RankedStory]:
    if limit <= 0:
        return []
    ranked = score_candidates(stories, profile, articles_by_id)

    # Diversity: no single primary tag fills more than ~40% of the digest.
    cap = max(1, math.ceil(limit * MAX_PER_TAG_FRACTION))
    picked, per_tag = [], {}
    for r in ranked:
        primary = r.story.tags[0] if r.story.tags else ""
        if per_tag.get(primary, 0) >= cap:
            continue
        per_tag[primary] = per_tag.get(primary, 0) + 1
        picked.append(r)
        if len(picked) == limit:
            break
    return picked
