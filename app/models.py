"""Data types passed between pipeline stages. Change these in their own PR."""
from datetime import date, datetime
from enum import Enum

from pydantic import BaseModel, Field, field_validator

from app.config import MAX_STORIES


class Depth(str, Enum):
    brief = "brief"        # 1-2 sentences
    standard = "standard"  # short paragraph
    deep = "deep"          # several paragraphs


class UserProfile(BaseModel):
    user_id: int
    location: str = ""                 # e.g. "Iowa City, IA"
    teams: list[str] = []              # e.g. ["Iowa Hawkeyes", "Chicago Cubs"]
    leagues: list[str] = []            # e.g. ["ncaafb", "mlb"]
    topics: list[str] = []             # e.g. ["technology", "local politics"]
    depth: Depth = Depth.standard
    leaning: str = "balanced"          # desired leaning of sources
    audio: bool = False
    weather: bool = True
    story_limit: int | None = Field(default=None, ge=1, le=MAX_STORIES)
    tts_speed: float = Field(default=1.0, ge=0.75, le=2.0)

    @field_validator("story_limit", mode="before")
    @classmethod
    def cap_legacy_limit(cls, value, info):
        # Saved profiles previously allowed up to 50 stories.
        if info.mode == "json" and isinstance(value, int):
            return min(value, MAX_STORIES)
        return value


class Article(BaseModel):
    id: int | None = None
    source: str                        # "newsapi", "currentsapi", "newsdataio", ...
    url: str
    title: str
    description: str = ""
    content: str = ""
    published_at: datetime | None = None
    topic: str = ""
    interests: list[str] = []
    general: bool = True


class Story(BaseModel):
    """A cluster of articles about the same event."""
    id: int | None = None
    headline: str
    article_ids: list[int] = []
    tags: list[str] = []               # topic / region / team tags
    general: bool = True
    region: str = ""                   # "international" | "national" | "state" | "local"
    newsworthiness: int | None = Field(default=None, ge=1, le=10)
    article_type: str = ""
    missing_key_fact: bool = False
    needs_detail: bool = False


class GameResult(BaseModel):
    league: str
    home: str
    away: str
    home_score: int | None = None
    away_score: int | None = None
    status: str = ""                   # "final", "in progress", ...
    box_score: dict = {}


class RankedStory(BaseModel):
    story: Story
    score: float


class Citation(BaseModel):
    n: int = 0                         # the [n] number the summary uses for this source
    article_id: int
    url: str
    title: str


class Summary(BaseModel):
    story_id: int
    depth: Depth
    text: str
    citations: list[Citation] = []


class FactCheckResult(BaseModel):
    passed: bool
    unsupported_claims: list[str] = []


class Highlight(BaseModel):
    title: str
    url: str
    team: str = ""


class DigestItem(BaseModel):
    story_id: int
    headline: str
    region: str = ""
    tags: list[str] = []
    source_count: int = 0
    summary: Summary
    factcheck: FactCheckResult


class FetchedArticle(BaseModel):
    title: str
    url: str
    source: str
    interests: list[str]
    general: bool


class ForecastDay(BaseModel):
    day: date
    conditions: str
    high: int
    low: int
    precipitation: int | None = Field(default=None, ge=0, le=100)


class CityForecast(BaseModel):
    city: str
    comparison: str = ""
    is_day: bool = True
    time: datetime
    temperature: int
    feels_like: int
    conditions: str
    wind: int
    direction: str
    humidity: int
    days: list[ForecastDay] = Field(min_length=1)


class WeatherReport(BaseModel):
    state: str
    forecast: CityForecast | None = None
    forecast_unavailable: bool = False
    # None means the alert service was unavailable, not an all-clear.
    alerts: list[str] | None = None


class Digest(BaseModel):
    user_id: int
    weather: WeatherReport | None = None
    created_at: datetime = Field(default_factory=datetime.now)
    items: list[DigestItem] = []
    # Temporary collection preview. Older briefs have no snapshot.
    fetched_articles: list[FetchedArticle] | None = None
    sports_story_ids: list[int] = []
    standings: list[str] = []
    game_recaps: list[str] = []
    games: list[GameResult] = []
    highlights: list[Highlight] = []
    audio_path: str | None = None
