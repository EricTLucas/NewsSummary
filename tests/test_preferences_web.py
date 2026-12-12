from fastapi.testclient import TestClient

from app.models import UserProfile
from app.preferences.profile import load_profile


def test_preferences_form_saves_profile_through_builder():
    from app.web.main import app

    client = TestClient(app)
    response = client.post("/preferences", data={
        "location": "Iowa City, IA",
        "teams": "Iowa Hawkeyes, Chicago Cubs",
        "leagues": "ncaafb, mlb",
        "topics": "technology, local news",
        "depth": "deep",
        "leaning": "balanced",
        "audio": "true",
        "story_limit": "8",
        "tts_speed": "1.25",
    }, follow_redirects=False)

    assert response.status_code == 303
    profile = load_profile(1)
    assert isinstance(profile, UserProfile)
    assert profile.location == "Iowa City, IA"
    assert profile.teams == ["Iowa Hawkeyes", "Chicago Cubs"]
    assert profile.depth.value == "deep"
    assert profile.audio is True
    assert profile.story_limit == 8
    assert profile.tts_speed == 1.25
    form = client.get("/preferences").text
    assert 'value="8"' in form
    assert 'value="1.25" data-unit="×"' in form
    assert 'value="technology" checked' in form
    assert 'value="local news"' in form
    assert 'value="ncaafb" checked' in form


def test_preferences_defaults_and_multiple_selections():
    from app.web.main import app

    client = TestClient(app)
    form = client.get("/preferences").text
    assert 'name="audio" value="true" checked' in form
    assert 'name="leaning" value="balanced" checked' in form
    assert form.count('name="leaning"') == 3
    assert form.count('type="range"') == 2
    assert "three-day forecast" not in form
    response = client.post("/preferences", data={
        "topics": ["science", "world", "Science, local politics"],
        "leagues": ["nfl", "nba", "National Football League, NCAA hockey"],
        "leaning": "right", "story_limit": "23", "tts_speed": "1.35",
    }, follow_redirects=False)
    assert response.status_code == 303
    saved = load_profile(1)
    assert saved.topics == ["science", "world", "local politics"]
    assert saved.leagues == ["nfl", "nba", "NCAA hockey"]
    assert not saved.audio and saved.leaning == "right"
    assert saved.story_limit == 23 and saved.tts_speed == 1.35
    form = client.get("/preferences").text
    assert 'name="audio" value="true" checked' not in form
    assert 'name="leaning" value="right" checked' in form
    assert 'value="NCAA hockey"' in form
    assert 'value="local politics"' in form


def test_story_slider_and_first_brief():
    from app.web.main import app

    client = TestClient(app)
    form = client.get("/preferences").text
    assert 'name="story_limit" min="1" max="25"' in form and 'value="12"' in form
    assert UserProfile.model_validate_json('{"user_id":1,"story_limit":50}').story_limit == 25
    page = client.post("/preferences", data={"story_limit": "25"})
    assert "Good morning</h1>" in page.text and "No brief yet" not in page.text
    assert load_profile(1).story_limit == 25


def test_bad_brief_settings_are_rejected():
    from app.web.main import app

    client = TestClient(app)
    for data in ({"story_limit": "0"}, {"story_limit": "26"}, {"tts_speed": "3"}):
        assert client.post("/preferences", data=data).status_code == 422
    assert load_profile(1) is None
