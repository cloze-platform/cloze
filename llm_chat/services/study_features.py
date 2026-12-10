"""Study features: the admin decides what a server allows, and each study
decides what it uses.

A feature has the study's own column on ProviderFeatureFlags, which the
researcher sets in Study settings, and the admin's switch in AdminSettings.
There are two kinds:
- ALLOW: the admin's switch is a ceiling. Off turns the feature off in every
  study. On lets each study choose.
- REQUIRE: the admin's switch is a floor, for safety. On makes every study use
  the feature. Off lets each study choose.
A study's NULL is on.

Callers ask enabled(), not Settings.get(): get() lets a study column override
the admin row of the same name, and that is the wrong rule here.
"""
from dataclasses import dataclass

from ..utils.settings_resolution import Settings

ALLOW, REQUIRE = "allow", "require"


@dataclass(frozen=True)
class Feature:
    column: str      # ProviderFeatureFlags: the study's choice
    admin_key: str   # AdminSettings: the server's switch
    kind: str        # ALLOW or REQUIRE
    name: str        # for messages


SAFETY_PLAN = Feature("require_safety_plan", "require_safety_plan", REQUIRE, "Safety plan")
THINGS_TO_AVOID = Feature("allow_patient_anti_patterns", "allow_patient_anti_patterns", ALLOW, "Things to avoid")
NOTEBOOK = Feature("notebook_enabled", "users_can_save_selections", ALLOW, "Notebook")
FEATURES = (SAFETY_PLAN, THINGS_TO_AVOID, NOTEBOOK)
BY_COLUMN = {f.column: f for f in FEATURES}

LOCKED_NOTES = {
    ALLOW: "Your admin has turned this off on this Cloze.",
    REQUIRE: "Your admin requires this in every study.",
}

# YouTube videos on study pages and the Home message: the admin's switch only.
# A study that doesn't want videos doesn't add any.
VIDEOS_KEY = "allow_youtube_videos"


def _settings(settings_or_provider_id):
    if isinstance(settings_or_provider_id, Settings):
        return settings_or_provider_id
    return Settings(settings_or_provider_id)


def _admin(feature, settings):
    return bool(settings.admin_value(feature.admin_key, True))


def _study(feature, settings):
    return settings.study_value(feature.column) is not False


def enabled(feature, settings):
    """Whether the feature is on for this study's participants. settings: a
    Settings, or a provider id (None: the admin's rule and the default)."""
    settings = _settings(settings)
    if feature.kind == ALLOW:
        return _admin(feature, settings) and _study(feature, settings)
    return _admin(feature, settings) or _study(feature, settings)


def locked(feature, settings):
    """True when the admin's switch decides, whatever the study chose."""
    settings = _settings(settings)
    admin = _admin(feature, settings)
    return not admin if feature.kind == ALLOW else admin


def state(feature, settings):
    """What Study settings shows: the study's choice, what participants get,
    and whether the admin's switch decides it."""
    settings = _settings(settings)
    return {"on": _study(feature, settings), "effective": enabled(feature, settings),
            "locked": locked(feature, settings)}


def videos_allowed(settings=None):
    return bool(_settings(settings).admin_value(VIDEOS_KEY, True))


def check_choice(feature, value, settings):
    """A researcher's new value for a feature, checked. Raises ValueError with
    a message safe to show."""
    if not isinstance(value, bool):
        raise ValueError(f"{feature.column} must be true or false")
    if locked(feature, settings) and value != enabled(feature, settings):
        raise ValueError(f"{feature.name}: {LOCKED_NOTES[feature.kind]}")
    return value
