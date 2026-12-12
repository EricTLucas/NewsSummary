"""Summarize a story with citations (Claude Sonnet 5.5). Owner: Braden."""
import re

from app import config, llm
from app.models import Article, Citation, Depth, Story, Summary, UserProfile
from app.processing.text import clean
from app.summarize import prompts

MAX_SOURCE_CHARS = 2500   # per source, keeps prompts (and cost) bounded
_CITE = re.compile(r"\[(\d+)\]")


def source_text(a: Article) -> str:
    description, body = clean(a.description), clean(a.content)
    if description in body:
        return body[:MAX_SOURCE_CHARS]
    if body in description:
        return description[:MAX_SOURCE_CHARS]
    return f"{description}\n{body}"[:MAX_SOURCE_CHARS]


def format_sources(articles: list[Article]) -> str:
    return "\n\n".join(
        f"[{i}] {a.title} ({a.source})\n{source_text(a)}" for i, a in enumerate(articles, start=1)
    )


def summarize(story: Story, articles: list[Article], profile: UserProfile,
              depth: Depth | None = None) -> Summary:
    depth = depth or profile.depth

    if config.OFFLINE_MODE:
        text = f"Placeholder summary of '{story.headline}' [1]."
    else:
        prompt = prompts.SUMMARIZER_USER.format(
            profile=profile.model_dump_json(include={"location", "teams", "topics"}),
            depth_instructions=prompts.DEPTH_INSTRUCTIONS[depth.value],
            sources=format_sources(articles),
        )
        text = llm.claude(prompt, model=config.SUMMARIZER_MODEL,
                          system=prompts.SUMMARIZER_SYSTEM).strip()

    # Only list sources the summary actually cites (fall back to all if it cites none).
    cited = {int(n) for n in _CITE.findall(text) if 1 <= int(n) <= len(articles)}
    citations = [Citation(n=i, article_id=a.id or 0, url=a.url, title=a.title)
                 for i, a in enumerate(articles, start=1) if not cited or i in cited]
    return Summary(story_id=story.id or 0, depth=depth, text=text, citations=citations)
