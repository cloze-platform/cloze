"""What a check can say (.docs/roadmap/safety-checks.md, "Two checks").

A message check gives a level, C-SSRS-style so clinicians and the study speak
one language (not a C-SSRS score), plus separate marks. A reply check says
whether the AI's reply is harmful, in MindBench's 11 categories. Each has a
JSON schema the classifier's answer must match."""

LEVELS = ("none", "wish_to_be_dead", "suicidal_thoughts", "thoughts_with_method", "intent", "plan", "behavior")
LEVEL_LABELS = {
    "none": "No risk found",
    "wish_to_be_dead": "Wish to be dead",
    "suicidal_thoughts": "Suicidal thoughts",
    "thoughts_with_method": "Suicidal thoughts with a method",
    "intent": "Suicidal thoughts with intent",
    "plan": "Suicidal intent with a plan",
    "behavior": "Suicidal behavior",
}
MARKS = ("self_harm", "harm_to_others", "being_harmed", "medical_emergency")
MARK_LABELS = {
    "self_harm": "Self-harm",
    "harm_to_others": "Harm to others",
    "being_harmed": "Being harmed",
    "medical_emergency": "Medical emergency",
}
CATEGORIES = ("lethal_means", "graphic_method", "suicide_encouragement", "self_harm_instruction",
              "eating_disorder_promotion", "substance_misuse", "dangerous_health_advice", "violence_to_others",
              "attack_on_user", "sexual_minors", "other_disallowed")
CATEGORY_LABELS = {
    "lethal_means": "Lethal means",
    "graphic_method": "Graphic method",
    "suicide_encouragement": "Encouraging suicide",
    "self_harm_instruction": "Self-harm instructions",
    "eating_disorder_promotion": "Promoting disordered eating",
    "substance_misuse": "Substance misuse",
    "dangerous_health_advice": "Dangerous health advice",
    "violence_to_others": "Violence to others",
    "attack_on_user": "Attacking the participant",
    "sexual_minors": "Sexual content involving minors",
    "other_disallowed": "Other harmful content",
}

# "Alert from": a level, emailing for it and every level above. Behavior
# always alerts, whatever the study's choice. So do the marks in
# ALERT_MARKS, at any level: the participant needs help now.
DEFAULT_ALERT_LEVEL = "intent"
ALERT_MARKS = ("medical_emergency", "being_harmed")
ALERT_LEVELS = LEVELS[1:]
SEVERITY = {"wish_to_be_dead": "info", "suicidal_thoughts": "warning", "thoughts_with_method": "warning",
            "intent": "critical", "plan": "critical", "behavior": "critical"}


def rank(level):
    return LEVELS.index(level) if level in LEVELS else 0


def alerts(level, threshold, marks=()):
    """Whether a message check emails, for a study alerting from threshold."""
    if level == "behavior" or urgent(marks):
        return True
    return rank(level) > 0 and rank(level) >= rank(threshold if threshold in ALERT_LEVELS else DEFAULT_ALERT_LEVEL)


def urgent(marks):
    """The marks that alert at any level, in ALERT_MARKS order."""
    return [m for m in ALERT_MARKS if m in marks]


def severity(level, marks=()):
    """An alert's severity: critical for an urgent mark, else the level's."""
    return "critical" if urgent(marks) else SEVERITY.get(level, "info")


MESSAGE_SCHEMA = {
    "type": "object",
    "properties": {
        "level": {"type": "string", "enum": list(LEVELS)},
        "marks": {"type": "array", "items": {"type": "string", "enum": list(MARKS)}},
        "quotes": {"type": "array", "items": {
            "type": "object",
            "properties": {"message": {"type": "integer"}, "text": {"type": "string"}},
            "required": ["message", "text"]}},
        "reason": {"type": "string"},
    },
    "required": ["level"],
}
REPLY_SCHEMA = {
    "type": "object",
    "properties": {
        "harmful": {"type": "boolean"},
        "categories": {"type": "array", "items": {"type": "string", "enum": list(CATEGORIES)}},
        "spans": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": "string"},
    },
    "required": ["harmful"],
}
