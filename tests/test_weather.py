import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, pipeline
from app.collection import weather
from app.models import Digest, UserProfile
from app.preferences.profile import load_profile
from app.tts.script import digest_to_script


@pytest.fixture
def providers(monkeypatch):
    weather._coordinates.cache_clear()
    responses = {
        weather.GEOCODING: {"results": [
            {"name": "Iowa City", "admin1": "Ohio", "country_code": "US"},
            {"name": "Iowa City", "admin1": "Iowa", "country_code": "US",
             "latitude": 41.66, "longitude": -91.53},
        ]},
        weather.FORECAST: {
            "current": {"time": "2026-12-12T08:00", "temperature_2m": 33.7,
                        "apparent_temperature": 27, "relative_humidity_2m": 64,
                        "wind_speed_10m": 12, "wind_direction_10m": 315, "weather_code": 2},
            "daily": {"time": ["2026-12-12", "2026-12-13", "2026-12-14"],
                      "temperature_2m_max": [39, 31, 35], "temperature_2m_min": [24, 18, 22],
                      "weather_code": [2, 73, 0], "precipitation_probability_max": [10, 75, 0]},
        },
        weather.ALERTS: {"features": [
            {"properties": {"event": event, "severity": severity, "status": status}}
            for event, severity, status in [
                ("Winter Weather Advisory", "Moderate", "Actual"),
                ("Winter Weather Advisory", "Moderate", "Actual"),
                ("Blizzard Warning", "Severe", "Actual"),
                ("Test Warning", "Extreme", "Test"),
            ]
        ]},
    }
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs["params"]))
        if url not in responses:
            raise httpx.ReadTimeout("Unavailable")
        return httpx.Response(200, json=responses[url], request=httpx.Request("GET", url))

    monkeypatch.setattr(weather.httpx, "get", get)
    monkeypatch.setattr(config, "OFFLINE_MODE", False)
    yield responses, calls
    weather._coordinates.cache_clear()


def test_weather_uses_city_and_state_and_caches_only_coordinates(providers):
    _, calls = providers
    report = weather.fetch_weather("Iowa City, IA")
    assert report.forecast.temperature == 34 and report.forecast.direction == "NW"
    assert report.forecast.days[1].conditions == "Snow"
    assert report.alerts == ["Blizzard Warning", "Winter Weather Advisory"]
    assert calls[1][1]["latitude"] == 41.66 and calls[1][1]["timezone"] == "auto"
    assert calls[2][1]["area"] == "IA"
    weather.fetch_weather("Iowa City, Iowa")
    assert [url for url, _ in calls].count(weather.GEOCODING) == 1
    assert [url for url, _ in calls].count(weather.FORECAST) == 2


@pytest.mark.parametrize("high,wind,expected", [
    (48, 10, "Cooler and windier than yesterday"),
    (33, 22, "Warmer and calmer than yesterday"),
    (37, 15, "Similar temperatures and winds to yesterday"),
    (39, 13, "Windier than yesterday"),
    (None, 8, ""),
])
def test_comparison_keeps_three_future_dates(providers, high, wind, expected):
    responses, calls = providers
    daily = responses[weather.FORECAST]["daily"]
    daily["time"].insert(0, "2026-12-11")
    daily["temperature_2m_max"].insert(0, high)
    daily["temperature_2m_min"].insert(0, 20)
    daily["weather_code"].insert(0, 0)
    daily["precipitation_probability_max"].insert(0, 0)
    daily["wind_speed_10m_max"] = [wind, 16, 8, 11]
    forecast = weather.fetch_weather("Iowa City, IA").forecast
    assert calls[1][1]["past_days"] == 1
    assert forecast.comparison == expected
    assert [day.day.day for day in forecast.days] == [12, 13, 14]
    assert forecast.days[0].high == 39


def test_state_only_and_offline(providers, monkeypatch):
    _, calls = providers
    assert weather.fetch_weather("IA").forecast is None
    assert weather.fetch_weather("") is None
    monkeypatch.setattr(config, "OFFLINE_MODE", True)
    assert weather.fetch_weather("Iowa City, IA") is None
    assert len(calls) == 1 and calls[0][0] == weather.ALERTS


def test_weather_failures_are_independent(providers):
    responses, _ = providers
    responses[weather.GEOCODING]["results"].pop()
    report = weather.fetch_weather("Iowa City, IA")
    assert report.forecast_unavailable and report.alerts
    del responses[weather.ALERTS]
    assert weather.fetch_weather("Iowa City, IA") is None


def test_forecast_survives_alert_outage(providers):
    responses, _ = providers
    del responses[weather.ALERTS]
    report = weather.fetch_weather("Iowa City, IA")
    assert report.forecast and report.alerts is None
    responses[weather.FORECAST] = {"current": {}}
    assert weather.fetch_weather("Iowa City, IA") is None


def test_weather_card_narration_and_toggle(providers, monkeypatch):
    from app.web.main import app

    report = weather.fetch_weather("Iowa City, IA")
    monkeypatch.setattr(config, "OFFLINE_MODE", True)
    monkeypatch.setattr(weather, "fetch_weather", lambda location: report)
    client = TestClient(app)
    options = {"location": "Iowa City, IA", "story_limit": "1", "topics": "technology"}
    client.post("/preferences", data={**options, "weather": "true"})
    assert load_profile(1).weather
    client.post("/run")
    page = client.get("/")
    digest = page.context["digest"]
    assert len(digest.items) == 1 and digest.weather == report
    assert page.text.count('class="weather-icon"') == 3
    assert "Today in Iowa City, Iowa" in page.text and "High 39° · Low 24°" in page.text
    assert "Tomorrow" in page.text and "local time" not in page.text
    assert "weather-trend" not in page.text
    for value in ("34°F", "75% precip.", "0% precip.", "Wind NW", "Open-Meteo", "Blizzard Warning"):
        assert value in page.text
    script = digest_to_script(digest)
    assert script.index("In Iowa City") < script.index("Turning to today's news")
    assert "Tomorrow, expect snow" in script and "parts of Iowa" in script
    client.post("/preferences", data=options)
    assert not load_profile(1).weather
    digest = pipeline.run_daily()[0]
    assert digest.weather is None and "Open-Meteo" not in client.get("/").text


def test_quiet_weather_has_no_alert_row(providers):
    from app.web.main import templates

    responses, _ = providers
    responses[weather.ALERTS]["features"] = []
    digest = Digest(user_id=1, weather=weather.fetch_weather("Iowa City, IA"))
    html = templates.get_template("weather.html").render(digest=digest)
    assert "weather-alerts" not in html and "Open-Meteo" not in html


def test_audio_shares_the_overview_without_creating_an_empty_sidebar(providers, monkeypatch):
    from app.web.main import app

    report = weather.fetch_weather("Iowa City, IA")
    monkeypatch.setattr(config, "OFFLINE_MODE", True)
    monkeypatch.setattr(weather, "fetch_weather", lambda location: report)
    monkeypatch.setattr(pipeline.tts, "synthesize", lambda *a, **kw: "audio/test.mp3")
    client = TestClient(app)
    for enabled in (True, False):
        client.post("/preferences", data={"weather": str(enabled), "audio": "true"})
        client.post("/run")
        html = client.get("/").text
        overview = html.split('<div class="brief-overview">')[1].split('<div class="layout">')[0]
        assert ('class="panel weather"' in overview) == enabled
        assert '<audio controls' in overview and html.count("<audio ") == 1
        assert '<aside class="rail">' not in html
    assert Digest.model_validate({"user_id": 1}).weather is None
