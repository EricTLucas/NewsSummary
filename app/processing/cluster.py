"""Group articles about the same event into Stories. Owner: Braden.

Complete-linkage agglomerative clustering on character n-gram TF-IDF vectors
(cosine distance).
Articles from different providers about the same event end up in one Story,
which is what the summarizer cites from.
"""
import re

import numpy as np
from sklearn.cluster import AgglomerativeClustering
from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS
from sklearn.metrics.pairwise import cosine_similarity

from app.models import Article, Story
from app.processing.text import article_text, cluster_vectorizer

# Require both character similarity and shared headline terms across each cluster.
DISTANCE_THRESHOLD = 0.85
MIN_HEADLINE_OVERLAP = 0.4
MAX_SOURCES_PER_STORY = 6
SHARED_PASSAGE_WORDS = 12
HEADLINE_STOP_WORDS = ENGLISH_STOP_WORDS.union({
    "new", "latest", "breaking", "live", "updates", "nba", "nfl", "mlb", "nhl", "cup",
})
PREVIEW = re.compile(r"\b(?:poised|expected|set|preparing|likely|plans?) to\b", re.I)
ACTION = re.compile(
    r"\b(pass|approv|sign|reject|acquir|hir|resign)(?:e|es|ed|s)?\b", re.I,
)
GENERIC_OBJECTS = {"bill", "measure", "legislation", "proposal", "deal", "plan", "vote",
                   "spending", "funding", "government", "avert", "deadline", "hours"}


def headline_terms(title: str) -> set[str]:
    title = re.split(r"\s+[-|–—]\s+", title, maxsplit=1)[0]
    return set(re.findall(r"\b\w{3,}\b", title.casefold())) - HEADLINE_STOP_WORDS


def event_parts(title):
    """Match a preview to its outcome using actor, action and specific subject."""
    action = ACTION.search(title)
    if not action:
        return None
    actor = headline_terms(PREVIEW.sub("", title[:action.start()]))
    subject = headline_terms(title[action.end():]) - GENERIC_OBJECTS
    return actor, action[1].lower(), subject


def syndicated_pairs(articles, terms):
    """Find reused wire copy even with a new headline, dateline or byline."""
    passages = {}
    evidence = []
    for i, article in enumerate(articles):
        text = (article.description or article.content)[:1200]
        words = re.findall(r"\w+", text.casefold())
        evidence.append(terms[i] | set(words))
        matched = set()
        for start in range(len(words) - SHARED_PASSAGE_WORDS + 1):
            passage = tuple(words[start:start + SHARED_PASSAGE_WORDS])
            if len(set(passage) - HEADLINE_STOP_WORDS) < 5:
                continue
            previous = passages.setdefault(passage, set())
            for j in previous - matched:
                # Shared boilerplate alone is not evidence of a shared event.
                if (terms[i] & terms[j] and len(terms[i] & evidence[j]) >= 2
                        and len(terms[j] & evidence[i]) >= 2):
                    yield i, j
                matched.add(j)
            previous.add(i)


def story_distances(articles, vectors):
    distances = np.clip(1 - cosine_similarity(vectors), 0, 1)
    np.fill_diagonal(distances, 0)
    terms = [headline_terms(a.title) for a in articles]
    for i, j in zip(*np.where(np.triu(distances < DISTANCE_THRESHOLD, k=1))):
        # Two common words alone are weak evidence in long headlines.
        shared = len(terms[i] & terms[j])
        shorter, longer = sorted((len(terms[i]), len(terms[j])))
        # A team or player's name can be the entire overlap between two reports.
        weak_overlap = shared < 2 or (shared < shorter and shared < MIN_HEADLINE_OVERLAP * longer)
        if not shorter or (terms[i] != terms[j] and weak_overlap):
            distances[i, j] = distances[j, i] = 1

    # A confirmed update can use very different wording from the preview.
    events = [event_parts(a.title) for a in articles]
    previews = [bool(PREVIEW.search(a.title)) for a in articles]
    for i, event in enumerate(events):
        if not event or not previews[i]:
            continue
        actor, verb, subject = event
        for j, outcome in enumerate(events):
            if not outcome or previews[j]:
                continue
            other_actor, other_verb, other_subject = outcome
            if verb == other_verb and actor & other_actor and subject & other_subject:
                distances[i, j] = distances[j, i] = min(distances[i, j], 0.5)
            elif verb == other_verb and actor and other_actor and subject and other_subject:
                distances[i, j] = distances[j, i] = 1
    # Give verified copies priority over looser similarities when building clusters.
    for i, j in syndicated_pairs(articles, terms):
        distances[i, j] = distances[j, i] = 0
    return distances


def _story(group: list[Article], vectors, rows: list[int]) -> Story:
    # Headline = the article closest to the cluster centroid (most representative).
    sub = vectors[rows]
    centroid = np.asarray(sub.mean(axis=0))
    similarities = cosine_similarity(sub, centroid).ravel()
    best = max(range(len(group)), key=lambda i: (
        not PREVIEW.search(group[i].title), round(float(similarities[i]), 6),
        bool(group[i].description or group[i].content),
    ))
    order = [best] + [i for i in range(len(group)) if i != best]
    members = [group[i] for i in order][:MAX_SOURCES_PER_STORY]

    tags: list[str] = []
    for a in group:
        for t in [a.topic, *a.interests]:
            if t and t not in tags:
                tags.append(t)
    return Story(
        headline=members[0].title,
        article_ids=[a.id for a in members if a.id],
        tags=tags,
        # A story is "general" (shown to everyone) if any source came from a general feed.
        general=any(a.general for a in group),
    )


def cluster(articles: list[Article]) -> list[Story]:
    articles = [a for a in articles if a.title]
    if not articles:
        return []
    if len(articles) == 1:
        return [_story(articles, cluster_vectorizer().fit_transform([article_text(articles[0])]), [0])]

    vectors = cluster_vectorizer().fit_transform([article_text(a) for a in articles])
    labels = AgglomerativeClustering(
        n_clusters=None, metric="precomputed", linkage="complete",
        distance_threshold=DISTANCE_THRESHOLD,
    ).fit_predict(story_distances(articles, vectors))

    groups: dict[int, list[int]] = {}
    for row, label in enumerate(labels):
        groups.setdefault(int(label), []).append(row)

    stories = [_story([articles[r] for r in rows], vectors, rows) for rows in groups.values()]
    # Bigger stories (more outlets covering them) first; stable for equal sizes.
    stories.sort(key=lambda s: len(s.article_ids), reverse=True)
    return stories
