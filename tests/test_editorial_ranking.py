from datetime import datetime, timedelta, timezone

from app.models import Article, Story, UserProfile
from app.processing import tagging
from app.ranking import rank
from app.ranking.editorial import select_stories


def test_search_hits_must_describe_the_story(monkeypatch):
    from app import config
    monkeypatch.setattr(config, "OFFLINE_MODE", False)
    cases = [
        ("Senate passes federal spending bill", ["state:iowa"], "politics"),
        ("Cyberattack affects justice department", ["gaming"], "cybersecurity"),
        ("Iowa City nonprofit needs donations", ["local:iowa city, iowa"], "other"),
        ("All-American WR Enters College Football Transfer Portal", ["nfl"], "sports"),
    ]
    articles = {i: Article(id=i, title=title, source="test", url="https://example.org",
                           interests=tags) for i, (title, tags, _) in enumerate(cases)}
    stories = [Story(id=i, headline=title, tags=tags, article_ids=[i])
               for i, (title, tags, _) in enumerate(cases)]
    labels = {i: {"topics": [topic], "matches": tags if i != 3 else []}
              for i, (_, tags, topic) in enumerate(cases)}
    monkeypatch.setattr(tagging, "_llm_labels", lambda records: labels)
    tagging.tag(stories, articles)
    assert stories[0].tags == ["politics"] and stories[0].region == "national"
    assert stories[1].tags == ["cybersecurity"]
    assert stories[2].region == "local"
    assert stories[3].missing_key_fact


def test_source_mix_changes_political_lead_and_backfills():
    now = datetime.now(timezone.utc)
    articles = {i: Article(id=i, title="Election news", source="test", url=f"https://www.{host}/",
                           published_at=now) for i, host in enumerate(["example.org", "cnn.com", "foxnews.com"])}
    stories = [Story(id=i, headline=a.title, tags=["politics"], article_ids=[i], newsworthiness=7)
               for i, a in articles.items()]
    for leaning, expected in [("balanced", 0), ("left", 1), ("right", 2)]:
        profile = UserProfile(user_id=1, leaning=leaning)
        pick, = select_stories(stories, profile, articles, limit=1, now=now)
        assert pick.id == expected
        replacement, = select_stories(stories, profile, articles, limit=1, now=now,
                                      check_story=lambda s: s.id != expected)
        assert replacement.id != expected
    stories[1].tags = ["sports"]
    assert rank.source_preference(stories[1], UserProfile(user_id=1, leaning="left"), articles) == 0


def test_local_slot_survives_sports_and_failed_checks():
    profile = UserProfile(user_id=1, location="Iowa City, IA", leagues=["nba"])
    city = "local:iowa city, iowa"
    stories = [
        Story(id=1, headline="Holiday store needs donations", region="local", tags=[city],
              newsworthiness=2, general=False, article_ids=[1]),
        Story(id=2, headline="State budget approved", region="state", tags=["state:iowa"],
              newsworthiness=8, general=False, article_ids=[2]),
        Story(id=3, headline="Another city", region="local", tags=["local:denver, colorado"],
              newsworthiness=10, general=False, article_ids=[3]),
    ]
    for i in range(4, 24):
        stories.append(Story(id=i, headline=f"Score {i}", tags=["sports", "nba", city],
                             region="local", newsworthiness=9, article_ids=[i]))
    articles = {s.id: Article(id=s.id, title=s.headline, source="test", url=f"https://example.org/{s.id}")
                for s in stories}
    for limit in (1, 10, 15):
        picks = select_stories(stories, profile, articles, limit=limit)
        assert stories[0] in picks and stories[2] not in picks and len(picks) <= limit
        picks = select_stories(stories, profile, articles, limit=limit, check_story=lambda s: s.id != 1)
        assert stories[1] in picks and stories[0] not in picks


def test_tagging_scores_in_existing_batch(monkeypatch):
    from app import config, llm

    calls = []

    def classify(prompt, **kwargs):
        calls.append(prompt)
        return """{"1":{"newsworthiness":9,"article_type":"discovery","topics":["science"]},
                   "2":{"newsworthiness":12,"article_type":[],"topics":null}}"""

    monkeypatch.setattr(config, "OFFLINE_MODE", False)
    monkeypatch.setattr(llm, "claude", classify)
    first, second = tagging.tag([Story(headline="New discovery"), Story(headline="Routine story")], {})
    assert len(calls) == 1
    assert (first.newsworthiness, first.article_type) == (9, "discovery")
    assert second.newsworthiness is None and second.article_type == ""


def test_syndicated_features_and_predictions_lose_to_real_developments():
    now = datetime.now(timezone.utc)
    titles = ["How did they do that? Inside a film set"] * 6 + [
        "Gemini in Chrome can now automatically apply saved skills",
        "Expert Predictions: Week 14 Picks",
        "Critical Windows vulnerability under mass exploitation",
        "Team hires head coach",
    ]
    articles = {i: Article(id=i, title=t, source="test", url=f"https://site{i}.com/story",
                           published_at=now) for i, t in enumerate(titles)}
    assert rank.independent_sources(list(articles.values())[:6]) == 1
    stories = [Story(id=0, headline=titles[0], article_ids=list(range(6)), tags=["entertainment"])]
    for i, topic in enumerate(["technology", "sports", "technology", "sports"], 6):
        stories.append(Story(id=i, headline=titles[i], article_ids=[i], tags=[topic]))
    profile = UserProfile(user_id=1, topics=["technology", "sports", "entertainment"])
    assert [s.id for s in select_stories(stories, profile, articles, limit=2, now=now)] == [8, 9]


def test_default_section_targets_and_unique_picks():
    now = datetime.now(timezone.utc)
    stories, articles = [], {}
    for i in range(24):
        topic = "world" if i < 8 else ("sports" if i >= 18 else ("science" if i % 2 else "health"))
        title = f"{topic} development {i}"
        articles[i] = Article(id=i, title=title, source="test", url=f"https://example.org/{i}",
                              published_at=now)
        stories.append(Story(id=i, headline=title, article_ids=[i], tags=[topic],
                             general=i < 8, newsworthiness=9 if i < 8 else 6))
    profile = UserProfile(user_id=1, topics=["sports", "science", "health"])
    picks = select_stories(stories, profile, articles, limit=15, now=now)
    assert len({story.id for story in picks}) == 15
    assert sum(s.general for s in picks) == 5
    assert sum("sports" in s.tags for s in picks) == 3


def test_major_headline_and_personal_picks_share_the_brief():
    now = datetime.now(timezone.utc)
    headlines = [
        "Officials order evacuation as wildfire spreads",
        "Senate passes bill last month",
        "Bills sign rookie lineman",
        "Best deals on Buffalo Bills jerseys",
        "Buffalo Bills announce new stadium plans",
        "Other city's evacuation order",
    ]
    articles = {}
    stories = []
    for i, title in enumerate(headlines):
        articles[i] = Article(id=i, title=title, source="test", url=f"https://example.com/{i}",
                              published_at=now - timedelta(days=5 if i == 1 else 0))
        tags = ["buffalo bills"] if i in (2, 3, 4) else ["politics"]
        stories.append(Story(id=i, headline=title, tags=tags, general=i < 2,
                             article_ids=[i]))
    profile = UserProfile(user_id=1, teams=["Buffalo Bills"])
    picked = select_stories(stories, profile, articles, limit=3, now=now)
    assert picked[0].id == 0
    assert any(s.id in (2, 4) for s in picked[1:])
    assert all(s.id not in (3, 5) for s in picked)


def test_gaming_promos_cannot_return_during_backfill():
    titles = [
        "No Xbox, no problem: 5 Best Samsung smart TVs for GTA VI over the cloud",
        "AMD is giving away 10 Lenovo Legion Go 2 handhelds to celebrate The Game Awards",
        "Corsair M75 Wireless RGB Gaming Mouse for $50 + free shipping",
        "Alienware 15 (DA15260) Review: Strong 1200p Gaming, But Watch for a Sale",
        "Our verdict on the new console",
        "Get a new console this week",
        "Publisher buys game studio for $2 billion",
    ]
    articles = {i: Article(id=i, title=t, source="test", url=f"https://example.org/{i}")
                for i, t in enumerate(titles)}
    stories = [Story(id=i, headline=t, tags=["gaming"], article_ids=[i], general=False,
                     article_type={4: "product_review", 5: "promotion"}.get(i, "report"))
               for i, t in enumerate(titles)]
    profile = UserProfile(user_id=1, topics=["gaming"])
    assert select_stories(stories, profile, articles, limit=15) == [stories[-1]]


def test_implicit_gift_guides_are_filtered_even_without_a_price():
    from app.ranking.editorial import excluded_article

    article = Article(id=1, source="test", url="https://omny.fm/shows/drivetime",
                      title="The tech you need this Christmas")
    assert excluded_article(article)
    article.title = "Gaming accessories you should buy this winter"
    assert excluded_article(article)
    article.title = "New rules change the devices you need to register"
    assert not excluded_article(article)


def test_large_brief_does_not_backfill_property_sales_or_sports_predictions():
    titles = ["Single-family home in Santa Rosa goes for $834,000",
              "Sale closed in Santa Rosa: $830,000 for a 3-bedroom home",
              "2027 ZiPS Projections: New York Yankees",
              "Santa Rosa home prices fall 10% as inventory doubles"]
    articles = {i: Article(id=i, title=t, source="test", url=f"https://example.org/{i}")
                for i, t in enumerate(titles, 1)}
    stories = [Story(id=i, article_ids=[i], headline=a.title, tags=["business"],
                     article_type="sports_prediction" if i == 3 else "report")
               for i, a in articles.items()]
    assert select_stories(stories, UserProfile(user_id=1), articles, limit=20) == [stories[-1]]


def test_product_recall_survives_shopping_filter():
    now = datetime.now(timezone.utc)
    title = "Company recalls battery packs over fire risk"
    article = Article(id=1, title=title, url="https://example.com/business/recall",
                      source="test", published_at=now)
    story = Story(id=1, headline=title, article_ids=[1])
    assert select_stories([story], UserProfile(user_id=1), {1: article}, limit=1, now=now) == [story]
