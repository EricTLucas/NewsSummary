"""Turn a digest into audio (OpenAI gpt-4o-mini-tts; ElevenLabs as alternative). Owner: Julian."""
from pathlib import Path
from tempfile import NamedTemporaryFile
from textwrap import wrap

from app import config, llm
from app.models import Digest
from app.tts.script import digest_to_script

AUDIO_DIR = config.ROOT / "audio"


def speech_options(speed: float) -> dict:
    if not config.TTS_MODEL.startswith("gpt-4o-mini-tts"):
        return {"speed": speed}
    # extra_body also works with SDK versions predating the instructions parameter.
    instructions = (
        "Deliver a conversational radio news briefing with relaxed, fluid phrasing. "
        "Keep a natural pitch and vary emphasis. Maintain momentum through each phrase, "
        "articulate names and scores clearly, and leave a short beat between stories. "
        "Read only the supplied script."
    )
    return {"speed": speed, "extra_body": {"instructions": instructions}}


def speech_chunks(script, limit=3800):
    """Keep story pauses intact and split oversized paragraphs only when necessary."""
    chunk = ""
    for paragraph in script.split("\n\n"):
        for part in wrap(paragraph, width=limit, break_on_hyphens=False):
            if chunk and len(chunk) + len(part) + 2 > limit:
                yield chunk
                chunk = ""
            chunk = f"{chunk}\n\n{part}" if chunk else part
    if chunk:
        yield chunk


def synthesize(digest: Digest, *, speed: float = 1.0) -> str | None:
    if config.OFFLINE_MODE or not config.OPENAI_API_KEY:
        return None
    AUDIO_DIR.mkdir(exist_ok=True)
    out = AUDIO_DIR / f"digest_{digest.user_id}_{digest.created_at:%Y%m%d_%H%M%S%f}.mp3"
    client = llm.openai_client()
    script = digest_to_script(digest)
    # Publish only after every segment has streamed successfully.
    with NamedTemporaryFile(dir=AUDIO_DIR, delete=False) as temp:
        staged = Path(temp.name)
    try:
        with staged.open("wb") as audio:
            for chunk in speech_chunks(script):
                with client.audio.speech.with_streaming_response.create(
                    model=config.TTS_MODEL, voice="alloy", input=chunk, response_format="mp3",
                    **speech_options(speed)
                ) as resp:
                    for data in resp.iter_bytes():
                        audio.write(data)
        staged.replace(out)
    finally:
        staged.unlink(missing_ok=True)
    return str(Path(out).relative_to(config.ROOT))
