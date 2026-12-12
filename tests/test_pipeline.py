from fastapi.testclient import TestClient

from app import pipeline
from app.models import UserProfile
from app.preferences.profile import load_profile, save_profile


def test_headline_only_skips_model_calls(monkeypatch):
    from app.models import Article, Story

    def unexpected_call(*args, **kwargs):
        raise AssertionError("No generated summary or check is needed for this headline")

    monkeypatch.setattr(pipeline.summarizer, "summarize", unexpected_call)
    monkeypatch.setattr(pipeline.factcheck, "check_summary", unexpected_call)
    title = "Senate passes funding bill"
    article = Article(id=3, source="newsapi", url="https://example.com/bill",
                      title=title, description=title + ".")
    summary, result = pipeline.summarize_and_check(
        Story(id=1, headline=title), [article], UserProfile(user_id=1))
    assert result.passed and summary.text == ""
    assert summary.citations[0].url == article.url


def test_teaser_requires_an_answer(monkeypatch):
    from app.models import Article, Story, FactCheckResult, Summary

    profile = UserProfile(user_id=1)
    title = "Why 2026 is the year of the ‘kidult’"
    story = Story(id=1, headline=title)
    article = Article(id=3, source="test", url="https://example.org/news", title=title)
    assert not pipeline.summarize_and_check(story, [article], profile)[1].passed
    article.description = "Adults now account for a growing share of toy sales."
    summary = Summary(story_id=1, depth=profile.depth, text=title + " [1].")
    monkeypatch.setattr(pipeline.summarizer, "summarize", lambda *args: summary)
    monkeypatch.setattr(pipeline.factcheck, "check_summary", lambda *args: FactCheckResult(passed=True))
    assert not pipeline.summarize_and_check(story, [article], profile)[1].passed
    summary.text = article.description + " [1]"
    assert pipeline.summarize_and_check(story, [article], profile)[1].passed


def test_topic_only_titles_cannot_run_without_a_finding(monkeypatch):
    from app.models import Article, Story, Summary

    profile = UserProfile(user_id=1)
    monkeypatch.setattr(pipeline.summarizer, "summarize", lambda *args: Summary(
        story_id=1, depth=profile.depth, text="HEADLINE_ONLY"))
    for title in ("2027 ZiPS Projections: New York Yankees", "Giants vs. 49ers Live Score - ESPN",
                  "Power rankings: NFC East", "Election results: Iowa"):
        source = Article(id=1, title=title, source="test", url="https://example.org",
                         description="Read more here.")
        summary, result = pipeline.summarize_and_check(Story(id=1, headline=title), [source], profile)
        assert summary is None and not result.passed


def test_snippet_can_add_one_detail_or_defer_to_headline(monkeypatch):
    from app import config, llm
    from app.models import Article, Story

    monkeypatch.setattr(config, "OFFLINE_MODE", False)
    title = "Senate passes funding bill"
    article = Article(id=3, source="newsapi", url="https://example.com/bill",
                      title=title, description="Lawmakers approved the measure 62–38 on Tuesday.")
    story = Story(id=1, headline=title)
    profile = UserProfile(user_id=1)
    replies = iter(["The vote was 62–38 on Tuesday [1].", "HEADLINE_ONLY"])
    monkeypatch.setattr(llm, "claude", lambda *a, **k: next(replies))
    assert "62–38" in pipeline.summary_for_story(story, [article], profile).text
    article.description = "Lawmakers have approved the funding measure."
    assert pipeline.summary_for_story(story, [article], profile).text == ""


def test_profile_roundtrip():
    save_profile(UserProfile(user_id=1, teams=["Iowa Hawkeyes"], topics=["technology"]))
    assert load_profile(1).teams == ["Iowa Hawkeyes"]


def test_daily_run_end_to_end():
    save_profile(UserProfile(user_id=1, topics=["technology"]))
    digests = pipeline.run_daily()
    assert len(digests) == 1
    assert digests[0].items, "digest should contain stories"
    assert digests[0].items[0].summary.citations, "summaries must carry citations"


def test_web_pages_load():
    from app.web.main import app
    client = TestClient(app)
    assert client.get("/preferences").status_code == 200
    assert client.get("/review").status_code == 200


def test_brief_hides_debug_collection(monkeypatch):
    from app import config
    from app.web.main import app

    profile = UserProfile(user_id=1, topics=["technology"])
    save_profile(profile)
    monkeypatch.setattr(config, "STORIES_PER_DIGEST", 1)
    client = TestClient(app)
    assert client.post("/run").status_code == 200
    page = client.get("/")
    assert len(page.context["digest"].items) == 1
    assert len(page.context["digest"].fetched_articles) > 1
    assert "All fetched articles" not in page.text
    assert "Every article collected" not in page.text


def test_scoreboard_groups_leagues_and_marks_only_final_winners(monkeypatch):
    from app.models import GameResult
    from app.web.main import app

    save_profile(UserProfile(user_id=1, leagues=["nba", "nfl"]))
    games = [
        GameResult(league="nba", away="Spurs", home="Celtics", away_score=84, home_score=94, status="final"),
        GameResult(league="nba", away="Team A", home="Team B", away_score=80, home_score=70, status="in progress"),
        GameResult(league="nfl", away="Bills", home="Rams", away_score=14, home_score=14, status="final"),
    ]
    monkeypatch.setattr(pipeline.espn, "fetch_scores", lambda league: [g for g in games if g.league == league])
    client = TestClient(app)
    client.post("/run")
    page = client.get("/").text
    assert 'class="story-grid"' in page
    assert page.count("<h3>NBA</h3>") == 1 and "<h3>NFL</h3>" in page
    assert page.count('class="team winner"') == 1
    assert '<span>Celtics</span><span class="points">94</span>' in page
    assert "Spurs 84 @ Celtics 94" not in page
