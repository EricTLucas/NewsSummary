"""Select general headlines first, then fill the brief with personalized stories."""
import math
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from app import config
from app.collection.interests import regional_searches
from app.ranking import rank
from app.ranking.signals import ADJUSTMENTS, labels


SHOPPING = re.compile(
    r"\b(?:coupon codes?|promo codes?|buying guide|gift guide|where to buy|shop now|"
    r"buy now|on sale for|lowest price|best (?:deals|prices)|deals on|"
    r"must-have (?:tech|gadgets|gear|gifts)|worth buying|add to (?:your )?cart|"
    r"(?:tech|gadgets?|gear|devices?|accessories|gifts?|products?) (?:that )?you "
    r"(?:need(?! to\b)|should buy|must own|need to buy)|"
    r"save (?:up to )?\$\d+|sponsored (?:post|content)|paid partnership)\b|"
    r"\b(?:free shipping|giveaways?|giving away|enter to win|back in stock|"
    r"watch for a sale|restock alert|on sale now|hands[- ]on review)\b|"
    r"\b(?:for just |for only |as low as |now only |now under |finally under )\$\d|"
    r"\b(?:bonus bets?|bonus code|betting promos?|black friday price)\b|"
    r"(?:\$\d[\d,.]*|\d+%) off\b|"
    r"\b(?:best|top)\s+(?:\w+\s+){0,4}(?:TVs?|monitors?|headsets?|controllers?|"
    r"headphones?|laptops?|consoles?|keyboards?|gaming mice|phones?|handhelds?)\b|"
    r"\b(?:review|tested):.*\b(?:gaming|laptop|performance|battery life|display|price)\b|"
    r"\b(?:\w*\d\w*|laptop|headset|controller|monitor|phone|mouse) review:", re.I,
)
SHOPPING_PATH = re.compile(r"/(?:coupons?|shopping|buying-guides|deals|giveaways)(?:/|$)", re.I)
PROPERTY_SALE = re.compile(
    r"\b(?:home|house|condo|condominium|townhouse|duplex|apartment)\b.{0,85}"
    r"\b(?:goes|sells|sold|changes hands|purchased) for \$[\d,]+|"
    r"\bsale closed in .{1,65}: \$[\d,]+ for (?:a |an )?.{0,40}\b(?:home|house|condo|apartment)\b",
    re.I,
)
SPORTS_GUIDE = re.compile(
    r"\b(?:best bets|expert picks|fantasy sleepers|betting odds)\b|"
    r"\b(?:vs\.?|versus)\s+.+\blive scores?\s*(?:[-–—|]|$)|"
    r"\bhow to watch\b.*\b(?:tv channel|live stream|kickoff)\b|"
    r"\bpicks:.*\bbets\b", re.I,
)


def excluded_headline(title):
    return bool(SHOPPING.search(title) or PROPERTY_SALE.search(title) or SPORTS_GUIDE.search(title))


def excluded_article(article):
    url = rank.article_url(article)
    host = (url.hostname or "").removeprefix("www.")
    return bool(host in {"dealnews.com", "slickdeals.net"}
                or excluded_headline(article.title) or SHOPPING_PATH.search(url.path)
                or re.search(r"\b(?:sponsored content|paid partnership|use (?:our |promo )?code)\b",
                             article.description, re.I))


def lead_priority(story, articles_by_id, now):
    """Keep a 48-hour window for leads and use freshness to break close scores."""
    kind, importance = labels(story)
    if ADJUSTMENTS[kind] < 0 or importance < 5:
        return 0
    sources = [articles_by_id[i] for i in story.article_ids if i in articles_by_id]
    dates = [a.published_at for a in sources if a.published_at]
    dates = [d if d.tzinfo else d.replace(tzinfo=timezone.utc) for d in dates]
    recent = [d for d in dates if now - timedelta(hours=48) <= d <= now]
    if not recent:
        return 0
    if importance < 6 and rank.independent_sources(sources) < 2:
        return 0
    hours = (now - max(recent)).total_seconds() / 3600
    return rank.editorial_score(story, articles_by_id) + (1 - hours / 48)


def local_candidates(ranked, profile):
    """Prefer the user's city, then state. Preserve score order within each area."""
    for search in reversed(regional_searches(profile.location)):
        for candidate in ranked:
            story = candidate.story
            if search.tag in story.tags and "sports" not in story.tags and labels(story)[0] != "promotion":
                yield story


def select_stories(stories, profile, articles_by_id, *, limit=None, now=None, check_story=None):
    limit = config.STORIES_PER_DIGEST if limit is None else limit
    if limit <= 0:
        return []
    now = now or datetime.now(timezone.utc)
    eligible = []
    for story in stories:
        sources = [articles_by_id[i] for i in story.article_ids if i in articles_by_id]
        if labels(story)[0] in {"promotion", "product_review", "sports_prediction"}:
            continue
        if not sources or excluded_headline(story.headline) or all(excluded_article(a) for a in sources):
            continue
        eligible.append(story)

    wanted = rank.profile_tags(profile)
    ranked = rank.score_candidates(eligible, profile, articles_by_id)
    local = None
    rejected = set()
    for story in local_candidates(ranked, profile):
        if story.id in rejected:
            continue
        if check_story is None or check_story(story):
            local = story
            break
        rejected.add(story.id)
    ranked = [candidate for candidate in ranked if candidate.story.id not in rejected]
    leads, personal, regional_sports = [], [], []
    for candidate in ranked:
        story = candidate.story
        if story.general:
            priority = lead_priority(story, articles_by_id, now)
            if priority:
                leads.append((priority + rank.source_preference(story, profile, articles_by_id), story))
        kind, importance = labels(story)
        if importance < 4 or ADJUSTMENTS[kind] < 0 or not wanted.intersection(story.tags):
            continue
        if story.region in ("local", "state") or "sports" in story.tags:
            regional_sports.append(story)
        else:
            personal.append(story)

    leads.sort(key=lambda pair: pair[0], reverse=True)
    picked = []
    counts = Counter()
    cap = math.ceil(limit * rank.MAX_PER_TAG_FRACTION)
    # Bound extra summary and verification calls if a provider repeatedly fails checks.
    max_checks = limit + max(3, limit // 3)

    def take(pool, slots):
        for story in pool:
            if slots <= 0 or len(picked) >= limit:
                break
            primary = story.tags[0] if story.tags else ""
            if story in picked or counts[primary] >= cap:
                continue
            if story.id in rejected:
                continue
            if story is not local and check_story:
                if len(picked) + len(rejected) >= max_checks:
                    break
                if not check_story(story):
                    rejected.add(story.id)
                    continue
            picked.append(story)
            counts[primary] += 1
            slots -= 1

    # At 15 stories reserve five general, seven personal, and three local/sports.
    general_slots = max(1, limit // 3)
    regional_slots = max(1 if local else 0, limit // 5)
    if local is not None:
        take([local], 1)
    take((story for _, story in leads), general_slots)
    if local is not None:
        # Keep the general headlines first in the spoken brief.
        picked.append(picked.pop(0))
    take(personal, limit - general_slots - regional_slots)
    take(regional_sports, regional_slots - (1 if local else 0))
    take((candidate.story for candidate in ranked), limit - len(picked))
    return picked
