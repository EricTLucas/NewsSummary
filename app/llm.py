"""Thin wrappers around the model providers so stages don't each build clients.

Summarizer and fact-checker deliberately use different providers (proposal:
a different model gives an independent view).
"""
import logging

from dotenv import dotenv_values

from app import config


class MissingModelKey(RuntimeError):
    def __init__(self, provider: str):
        self.provider = provider
        super().__init__(f"No API key configured for {provider}.")


def _model_key(provider: str) -> str:
    name = f"{provider.upper()}_API_KEY"
    key = dotenv_values(config.ENV_PATH, interpolate=False).get(name) or getattr(config, name)
    if not key or not key.strip():
        raise MissingModelKey(provider)
    return key.strip()


def anthropic_client():
    import anthropic
    return anthropic.Anthropic(api_key=_model_key("anthropic"))


def openai_client():
    from openai import OpenAI
    return OpenAI(api_key=_model_key("openai"))


def claude(prompt: str, model: str, system: str = "", max_tokens: int = 1024,
           json_schema: dict | None = None) -> str:
    """Single-turn Claude call, returns text."""
    options = {}
    if json_schema is not None:
        options["extra_body"] = {"output_config": {"format": {"type": "json_schema", "schema": json_schema}}}
    resp = anthropic_client().messages.create(
        model=model,
        max_tokens=max_tokens,
        system=system or None,
        messages=[{"role": "user", "content": prompt}],
        **options,
    )
    if json_schema is not None and resp.stop_reason != "end_turn":
        logging.getLogger(__name__).info("Structured reply stopped with %s (limit %d tokens)",
                                         resp.stop_reason, max_tokens)
    return "".join(b.text for b in resp.content if b.type == "text")


def openai_chat(prompt: str, model: str, system: str = "", json_mode: bool = False) -> str:
    """Single-turn OpenAI call, returns text. json_mode forces a JSON object reply."""
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    extra = {"response_format": {"type": "json_object"}} if json_mode else {}
    resp = openai_client().chat.completions.create(model=model, messages=messages, **extra)
    return resp.choices[0].message.content or ""


def strip_json(raw: str) -> str:
    """Remove ```json fences a model may wrap around JSON."""
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1] if "\n" in raw else ""
        raw = raw.rsplit("```", 1)[0]
    return raw.strip()
