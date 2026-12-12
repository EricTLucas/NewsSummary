"""Shared editorial categories and fallback labels for unclassified headlines."""
import re


ADJUSTMENTS = {
    "report": 0.0,
    "breaking": 3.0,
    "policy_decision": 2.5,
    "discovery": 2.0,
    "security_incident": 2.0,
    "sports_development": 1.5,
    "product_update": -2.0,
    "entertainment_feature": -2.5,
    "opinion": -2.5,
    "sports_prediction": -3.0,
    "product_review": -3.5,
    "promotion": -5.0,
}

# Conservative defaults when the tagger is offline or omits a field.
FALLBACKS = [
    ("sports_prediction", 2, r"expert (?:picks|predictions)|week \d+ picks|betting odds|score predictions"),
    ("entertainment_feature", 2, r"behind the scenes|making of (?:the |a )?(?:film|movie)|how did they do that|on the set of"),
    ("security_incident", 9, r"mass exploitation|actively exploited|major data breach"),
    ("breaking", 9, r"evacuat\w*|outbreak|earthquake|ceasefire|state of emergency|landfall|missile attack"),
    ("policy_decision", 8, r"election results|interest rate decision|(?:senate|congress|parliament|supreme court) (?:passes|rejects|approves|rules|blocks)"),
    ("sports_development", 7, r"season-ending injury|fires head coach|hires head coach"),
    ("product_review", 2, r"hands-on review|buying guide|best (?:laptops|phones|headphones)"),
    ("product_update", 3, r"can now automatically|rolls out (?:a )?new feature|adds (?:a )?new feature"),
    ("opinion", 3, r"^opinion|^editorial|^commentary"),
]


def labels(story):
    kind = story.article_type
    importance = story.newsworthiness
    if kind in ADJUSTMENTS and importance is not None:
        return kind, importance
    for category, score, pattern in FALLBACKS:
        if re.search(r"\b(?:" + pattern + r")\b", story.headline, re.I):
            return kind if kind in ADJUSTMENTS else category, importance or score
    return kind if kind in ADJUSTMENTS else "report", importance or 5
