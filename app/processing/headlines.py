"""Remove editorial labels from display copy without changing source titles."""
import re

_LABEL = r"(?:sources?|photos?|watch|videos?|listen|audio|gallery)"
_BADGE = rf"(?:\[\s*{_LABEL}\s*\]|\(\s*{_LABEL}\s*\))"
_PREFIX = re.compile(rf"^(?:(?:{_BADGE}|{_LABEL}\s*[:|–—-])\s*)+", re.I)
_SUFFIX = re.compile(rf"\s*(?:{_BADGE}|\s+[-|–—]\s*{_LABEL})(?=\s*(?:$|[-|–—]\s))", re.I)


def clean_headline(title: str) -> str:
    title = title.strip()
    return _SUFFIX.sub("", _PREFIX.sub("", title)).strip() or title
