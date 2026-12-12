"""Optional US weather snapshot for the daily brief."""
import logging
from datetime import date, timedelta
from functools import lru_cache

import httpx

from app import config
from app.collection.interests import STATES, normalized, regional_searches
from app.models import CityForecast, ForecastDay, WeatherReport

logger = logging.getLogger(__name__)
STATE_CODES = {name: code.upper() for code, name in STATES.items() if len(code) == 2}
GEOCODING = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST = "https://api.open-meteo.com/v1/forecast"
ALERTS = "https://api.weather.gov/alerts/active"
CONDITIONS = {
    0: "Clear", 1: "Mostly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Freezing fog", 51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",
    56: "Freezing drizzle", 57: "Freezing drizzle", 61: "Light rain", 63: "Rain",
    65: "Heavy rain", 66: "Freezing rain", 67: "Heavy freezing rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains",
    80: "Light showers", 81: "Showers", 82: "Heavy showers", 85: "Snow showers",
    86: "Heavy snow showers", 95: "Thunderstorms", 96: "Thunderstorms with hail",
    99: "Thunderstorms with heavy hail",
}
DIRECTIONS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def _get(url, **params):
    response = httpx.get(url, params=params, timeout=10, follow_redirects=True,
                         headers={"User-Agent": "NewsSummary-DailyBrief/1.0"})
    response.raise_for_status()
    return response.json()


@lru_cache(maxsize=256)
def _coordinates(city, state):
    """Cache successful lookups only. Never substitute another state's namesake."""
    data = _get(GEOCODING, name=f"{city}, {state}", countryCode="US", count=10)
    for place in data.get("results", []):
        if (normalized(place["name"]) == city and normalized(place["admin1"]) == state
                and place["country_code"] == "US"):
            return place["name"], place["latitude"], place["longitude"]
    raise ValueError("City not found in requested state")


def _comparison(daily, today):
    """Compare local daily highs and peak wind speeds, ignoring small changes."""
    yesterday = today - timedelta(days=1)
    if yesterday.isoformat() not in daily["time"]:
        return ""
    i = daily["time"].index(yesterday.isoformat())
    j = daily["time"].index(today.isoformat())
    changes = []
    for field, higher, lower in (("temperature_2m_max", "warmer", "cooler"),
                                 ("wind_speed_10m_max", "windier", "calmer")):
        values = daily.get(field) or []
        if len(values) <= max(i, j) or values[i] is None or values[j] is None:
            return ""
        delta = round(values[j]) - round(values[i])
        if abs(delta) >= 3:
            changes.append(higher if delta > 0 else lower)
    if not changes:
        return "Similar temperatures and winds to yesterday"
    return " and ".join(changes).capitalize() + " than yesterday"


def _forecast(city, state):
    name, lat, lon = _coordinates(city, state)
    data = _get(FORECAST, latitude=lat, longitude=lon, timezone="auto", forecast_days=3, past_days=1,
                temperature_unit="fahrenheit", wind_speed_unit="mph",
                current="temperature_2m,apparent_temperature,weather_code,relative_humidity_2m,"
                        "wind_speed_10m,wind_direction_10m,is_day",
                daily="temperature_2m_max,temperature_2m_min,weather_code,precipitation_probability_max,wind_speed_10m_max")
    current, daily = data["current"], data["daily"]
    days = []
    today = date.fromisoformat(current["time"][:10])
    start = daily["time"].index(today.isoformat())
    for i, day in enumerate(daily["time"][start:start + 3], start):
        chance = daily["precipitation_probability_max"][i]
        days.append(ForecastDay(day=day, high=round(daily["temperature_2m_max"][i]),
                                low=round(daily["temperature_2m_min"][i]),
                                conditions=CONDITIONS[daily["weather_code"][i]],
                                precipitation=round(chance) if chance is not None else None))
    return CityForecast(
        comparison=_comparison(daily, today), is_day=bool(current.get("is_day", 1)),
        city=name, time=current["time"], temperature=round(current["temperature_2m"]),
        feels_like=round(current["apparent_temperature"]), conditions=CONDITIONS[current["weather_code"]],
        humidity=round(current["relative_humidity_2m"]), wind=round(current["wind_speed_10m"]),
        direction=DIRECTIONS[int((current["wind_direction_10m"] + 22.5) // 45) % 8], days=days,
    )


def _alerts(state):
    features = _get(ALERTS, area=STATE_CODES[state], status="actual")["features"]
    priority = {"Extreme": 0, "Severe": 1, "Moderate": 2}
    events = {}
    for feature in features:
        alert = feature["properties"]
        if alert.get("status") != "Actual" or alert.get("messageType") == "Cancel":
            continue
        event = alert["event"]
        severity = priority.get(alert.get("severity"), 3)
        if severity < 3 or event.endswith(("Warning", "Watch", "Advisory")):
            events[event] = min(events.get(event, 3), severity)
    return sorted(events, key=lambda event: (events[event], event))


def fetch_weather(location: str) -> WeatherReport | None:
    areas = regional_searches(location)
    if config.OFFLINE_MODE or not areas:
        return None
    state = areas[0].state
    report = WeatherReport(state=state.title())
    # The two providers are independent. Keep either result if the other fails.
    if len(areas) > 1:
        try:
            report.forecast = _forecast(areas[1].keyword, state)
        except Exception as exc:
            report.forecast_unavailable = True
            logger.warning("City forecast unavailable (%s)", type(exc).__name__)
    try:
        report.alerts = _alerts(state)
    except Exception as exc:
        logger.warning("State alerts unavailable (%s)", type(exc).__name__)
    return report if report.forecast or report.alerts is not None else None
