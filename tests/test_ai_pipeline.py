"""Tests for clustering, tagging, ranking, summarizer citations and fact-check parsing."""
import json

from app import config, llm
from app.db import connect
from app.models import Article, Story, UserProfile
from app.processing import cluster, tagging
from app.ranking import rank
from app.summarize import factcheck, summarizer


def art(i, title, desc="", topic="", interests=(), general=True):
    return Article(id=i, source="test", url=f"https://example.com/{i}", title=title,
                   description=desc, topic=topic, interests=list(interests), general=general)


def test_cluster_groups_same_event_and_separates_others():
    articles = [
        art(1, "Fed raises interest rates by a quarter point", "The Federal Reserve raised rates on Wednesday."),
        art(2, "Federal Reserve hikes interest rates a quarter point", "Fed officials voted to raise rates."),
        art(3, "Iowa Hawkeyes beat Nebraska in rivalry game", "Iowa won the Heroes Game on Friday."),
        art(4, "Hawkeyes top Nebraska in Heroes Game rivalry", "Iowa beat Nebraska.", topic="sports"),
        art(5, "New iPhone release date announced", "Apple announced the date."),
    ]
    stories = cluster.cluster(articles)
    groups = sorted(sorted(s.article_ids) for s in stories)
    assert groups == [[1, 2], [3, 4], [5]]
    hawks = next(s for s in stories if 3 in s.article_ids)
    assert "sports" in hawks.tags


def test_wire_copies_with_different_headlines_form_one_story():
    lead = ("The kids at the children's hospital next to Kinnick Stadium in Iowa City "
            "are going to receive holiday gifts from a Tennessee fan on Saturday.")
    full = "Tennessee fan will go to Iowa children's hospital bearing gifts before Vols' CFP game"
    copies = [
        art(1, full, lead),
        art(2, "Vols fan hits Iowa hospital bearing gifts", lead),
        art(3, "Tennessee fans to visit children’s hospital",
            full + " By AP Sports Writer " + lead.replace("'", "’")),
        art(4, "Tennessee fan will go to Iowa children’s hospital bearing gifts", "IOWA CITY — " + lead),
        art(5, full, lead[:110] + "..."),
        art(6, "Rioux scores 18, UC Irvine knocks off Northern Iowa 89-79"),
    ]
    for articles in (copies, list(reversed(copies))):
        stories = cluster.cluster(articles)
        assert [sorted(s.article_ids) for s in stories] == [[1, 2, 3, 4, 5], [6]]


def test_shared_wire_boilerplate_is_not_a_match():
    boilerplate = "Get the latest news and local headlines from our reporters around the country every morning."
    stories = cluster.cluster([
        art(1, "Iowa hospital opens pediatric wing", boilerplate),
        art(2, "Iowa lawmakers pass school funding measure", boilerplate),
    ])
    assert len(stories) == 2


def test_shared_description_does_not_merge_unrelated_local_events():
    desc = "Local nonprofits collect donations for families over the holiday season."
    articles = [
        art(1, "Iowa City holiday store seeks donations", desc, interests=["local:iowa city, iowa"]),
        art(2, "Craig Young previews Sneaker Ball benefiting Charlotte nonprofits", desc),
    ]
    assert len(cluster.cluster(articles)) == 2


def test_new_executive_does_not_merge_an_order_with_a_hiring_story(monkeypatch):
    monkeypatch.setattr(config, "OFFLINE_MODE", False)
    national = art(1, "Trump seeks adult prosecution of minors for violent crimes in new executive order - NBC News")
    local = art(2, "Iowa Board of Regents hiring new executive director",
                "Iowa City officials will announce the hire.", interests=["state:iowa", "local:iowa city, iowa"])
    assert len(cluster.cluster([national, local])) == 2

    # Even a bad cluster and model label cannot transfer the second article's location.
    merged = Story(headline=national.title, article_ids=[1, 2], tags=local.interests)
    genuine = Story(headline=local.title, article_ids=[2], tags=local.interests)
    label = {"matches": local.interests, "region": "local"}
    monkeypatch.setattr(tagging, "_llm_labels", lambda records: {0: label, 1: label})
    tagging.tag([merged, genuine], {1: national, 2: local})
    assert merged.region == "national" and not set(merged.tags).intersection(local.interests)
    assert genuine.region == "local" and "state:iowa" in genuine.tags


def test_confirmed_vote_leads_preview_but_separate_votes_stay_separate():
    preview = art(1, "US Senate poised to pass spending bill to avert government shutdown - Reuters")
    result = art(2, "Senate Passes Shutdown Stopgap Just Hours Before Midnight Deadline [WATCH]",
                 "The Senate approved a funding bill through March 19.")
    for pair in ([preview, result], [result, preview]):
        story, = cluster.cluster(pair)
        assert story.headline == result.title and story.article_ids == [2, 1]
    for other in ("House passes spending bill to avert government shutdown",
                  "Senate passes farm spending bill"):
        assert len(cluster.cluster([preview, art(3, other)])) == 2


def test_team_name_and_league_do_not_make_two_reports_the_same_event():
    schedule = art(1, "Fox, NFL shuffle schedule to get Kansas City Chiefs telecast to more people")
    player = art(2, "How Kansas City Chiefs QB Patrick Mahomes became the NFL's toughest to sack")
    assert len(cluster.cluster([schedule, player])) == 2


def test_cluster_keeps_interests_and_general_flag():
    articles = [art(1, "Iowa City council votes on budget", interests=["local:iowa city, iowa"], general=False)]
    story, = cluster.cluster(articles)
    assert story.tags == ["local:iowa city, iowa"] and story.general is False


def test_tagging_regions_offline():
    stories = [Story(headline="a", tags=["state:iowa"]), Story(headline="b", tags=["world"]),
               Story(headline="c", tags=["business"])]
    assert [s.region for s in tagging.tag(stories, {})] == ["state", "international", "national"]


def test_tagging_uses_llm_labels(monkeypatch):
    monkeypatch.setattr(config, "OFFLINE_MODE", False)
    monkeypatch.setattr(llm, "claude", lambda *a, **k: '```json\n{"1": {"region": "international", "topics": ["politics", "bogus"]}}\n```')
    story, = tagging.tag([Story(headline="UK election results")], {})
    assert story.region == "international" and story.tags == ["politics"]


def test_rank_prefers_interests_and_skips_other_users_stories():
    stories = [
        Story(id=1, headline="Stock markets close mixed", tags=["business"], article_ids=[1]),
        Story(id=2, headline="Chicago Cubs sign a pitcher", tags=["sports", "chicago cubs"], article_ids=[2], general=False),
        Story(id=3, headline="Yankees trade rumors", tags=["sports", "new york yankees"], article_ids=[3], general=False),
    ]
    ranked = rank.rank(stories, UserProfile(user_id=1, teams=["Chicago Cubs"]), limit=5)
    ids = [r.story.id for r in ranked]
    assert ids[0] == 2 and 3 not in ids and 1 in ids


def test_feedback_changes_ranking():
    a = Story(headline="Tech company launches new chip", tags=["technology"], article_ids=[1])
    b = Story(headline="Senate debates spending bill", tags=["politics"], article_ids=[2])
    with connect() as conn:
        for s in (a, b):
            s.id = conn.execute("INSERT INTO stories (headline, tags_json, run_date) VALUES (?, ?, '2026-12-01')",
                                (s.headline, json.dumps(s.tags))).lastrowid
        conn.executemany("INSERT INTO feedback (user_id, story_id, value) VALUES (1, ?, ?)",
                         [(b.id, 1), (b.id, 1), (a.id, -1)])
    ranked = rank.rank([a, b], UserProfile(user_id=1), limit=2)
    assert [r.story.id for r in ranked] == [b.id, a.id]


def test_rank_diversity_cap():
    stories = [Story(id=i, headline=f"Game {i} recap", tags=["sports"], article_ids=[i]) for i in range(10)]
    stories.append(Story(id=99, headline="Budget news", tags=["business"], article_ids=[99]))
    ranked = rank.rank(stories, UserProfile(user_id=1, topics=["sports"]), limit=5)
    assert sum(r.story.tags[0] == "sports" for r in ranked) == 2 and ranked[-1].story.id == 99


def test_summary_lists_only_cited_sources(monkeypatch):
    monkeypatch.setattr(config, "OFFLINE_MODE", False)
    monkeypatch.setattr(llm, "claude", lambda *a, **k: "Rates rose a quarter point [2].")
    sources = [art(1, "One"), art(2, "Two")]
    s = summarizer.summarize(Story(id=1, headline="x"), sources, UserProfile(user_id=1))
    assert [c.article_id for c in s.citations] == [2]


def test_factcheck_claims_force_fail_and_bad_json_flags(monkeypatch):
    monkeypatch.setattr(config, "OFFLINE_MODE", False)
    monkeypatch.setattr(llm, "openai_chat", lambda *a, **k: '{"passed": true, "unsupported_claims": ["rose by half a point"]}')
    r = factcheck.check("summary", "source")
    assert not r.passed and r.unsupported_claims == ["rose by half a point"]
    monkeypatch.setattr(llm, "openai_chat", lambda *a, **k: "not json")
    assert not factcheck.check("summary", "source").passed


def test_feedback_one_vote_per_story_and_undo():
    from fastapi.testclient import TestClient
    from app.web.main import app

    with TestClient(app) as client:
        post = lambda v: client.post("/feedback", data={"story_id": 5, "value": v},
                                     headers={"Accept": "application/json"}).json()
        assert post(1) == {"story_id": 5, "value": 1}
        assert post(-1)["value"] == -1
        with connect() as conn:
            assert [r[0] for r in conn.execute("SELECT value FROM feedback WHERE story_id = 5")] == [-1]
        assert post(0)["value"] == 0
        with connect() as conn:
            assert conn.execute("SELECT COUNT(*) FROM feedback").fetchone()[0] == 0


def test_cite_links_escapes_text_and_links_numbers():
    from app.models import Citation
    from app.web.main import cite_links

    html = str(cite_links("<b>x</b> rose [1][2].", [Citation(n=1, article_id=1, url="https://a", title="A"),
                                                    Citation(n=2, article_id=2, url="https://b", title="B")]))
    assert "&lt;b&gt;" in html and 'href="https://a"' in html and 'href="https://b"' in html
    assert "rose<sup" in html
