from datetime import datetime
from types import SimpleNamespace

from app import config, llm
from app.models import Digest, GameResult
from app.tts.tts import digest_to_script, speech_chunks, speech_options


def test_opening_uses_brief_date_and_correct_ordinal():
    digest = Digest(user_id=1, created_at=datetime(2026, 12, 12))
    assert digest_to_script(digest).startswith("Today is Saturday, December 12th, and here's your daily brief.")
    for day, ordinal in [(1, "1st"), (11, "11th"), (13, "13th"), (22, "22nd"), (23, "23rd"), (31, "31st")]:
        digest.created_at = datetime(2026, 12, day)
        assert f"December {ordinal}," in digest_to_script(digest)


def test_natural_speed_uses_delivery_instructions(monkeypatch):
    monkeypatch.setattr(config, "TTS_MODEL", "gpt-4o-mini-tts")
    for speed in (0.75, 1.0, 1.25, 1.5, 2.0):
        options = speech_options(speed)
        assert options["speed"] == speed
        assert "natural pitch" in options["extra_body"]["instructions"]
    monkeypatch.setattr(config, "TTS_MODEL", "tts-1")
    assert speech_options(1.25) == {"speed": 1.25}


def story(headline, detail=""):
    summary = SimpleNamespace(text=detail, citations=[])
    return SimpleNamespace(headline=headline, summary=summary)


def test_headline_labels_are_silent_but_real_words_survive():
    digest = Digest(user_id=1)
    digest.items = [story("Sources: Team hires coach [WATCH] - ESPN"),
                    story("PHOTOS: Storm reaches coast (Video)"),
                    story("Watch prices rise as sources dry up")]
    script = digest_to_script(digest)
    assert "Team hires coach." in script and "Storm reaches coast." in script
    assert "Watch prices rise as sources dry up." in script
    assert not any(label in script for label in ["Sources:", "WATCH", "PHOTOS", "Video", "ESPN"])


def test_league_roundup():
    digest = Digest(user_id=1, games=[
        GameResult(league="nba", away="Knicks", home="Hornets", away_score=114, home_score=103),
        GameResult(league="nfl", away="Vikings", home="Patriots", away_score=10, home_score=9),
        GameResult(league="nba", away="Magic", home="Bulls", away_score=101, home_score=106),
        GameResult(league="mlb", away="Cubs", home="Reds"),
    ])
    script = digest_to_script(digest)
    assert "In the NBA, Knicks beat Hornets 114 to 103, and Bulls beat Magic 106 to 101." in script
    assert "In the NFL, Vikings beat Patriots 10 to 9." in script
    assert "None" not in script and "final" not in script.lower()


def test_script_can_group_stories_and_reject_incomplete_output(monkeypatch):
    digest = Digest(user_id=1, game_recaps=["Away 7 @ Home 7 (final)"])
    digest.items = [story("Markets slide - WSJ", "Stocks fell on Thursday [1]."),
                    story("Inflation data released - CNBC"), story("City opens new park - BBC")]
    monkeypatch.setattr(config, "OFFLINE_MODE", False)
    replies = iter(['[{"ids":[1,2],"text":"Markets fell as inflation data arrived."},'
                    '{"ids":[3],"text":"Meanwhile, the city opened a park."}]',
                    '[{"ids":[1],"text":"Only one story."}]'])

    def generate(prompt, **kwargs):
        assert all(name not in prompt for name in ("WSJ", "CNBC", "BBC", "[1]", "(final)"))
        return next(replies)

    monkeypatch.setattr(llm, "claude", generate)
    script = digest_to_script(digest)
    assert "arrived.\n\nMeanwhile," in script
    assert "Away and Home tied at 7 apiece." in script
    fallback = digest_to_script(digest)
    assert "Stocks fell on Thursday." in fallback
    assert "In other news, Inflation data released." in fallback
    assert "City opens new park." in fallback
    assert "WSJ" not in fallback and "final" not in fallback


def test_long_scripts_keep_paragraphs():
    script = "First story.\n\nSecond story.\n\nThird story."
    chunks = list(speech_chunks(script, limit=28))
    assert all(len(chunk) <= 28 for chunk in chunks)
    assert "\n\n".join(chunks) == script
