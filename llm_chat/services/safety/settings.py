"""Who checks and when: the deployment's classifier model (an admin's
choice) and each study's setting (a researcher's)."""
import json

from ...extensions import db
from ...models import AdminSettings, Model
from ..generation import adapters

CLASSIFIER_SETTING = "safety_classifier_model_id"
MODES = ("off", "record", "alert")
# Set by each study's researcher only (PUT /api/provider/my-flags); never an
# admin-wide AdminSettings row, which the generic admin settings POST refuses.
STUDY_SETTINGS = ("safety_checks", "safety_alert_level")
# The company that runs each provider's models. Researchers see it, because
# their consent forms name who reads participants' messages.
COMPANIES = {"google": "Google", "openai": "OpenAI", "anthropic": "Anthropic"}


def can_classify(model):
    """A model the classifier can use: its adapter asks for output matching a
    schema and sends a thinking level."""
    adapter = adapters.BY_PROVIDER.get(model.provider) if model is not None else None
    return bool(adapter and adapter.sends_schema and adapter.sends_reasoning_level)


def classifier_model_id():
    row = AdminSettings.query.filter_by(setting_name=CLASSIFIER_SETTING).first()
    try:
        return int(json.loads(row.setting_value)) if row and row.setting_value else None
    except (TypeError, ValueError):
        return None


def classifier_model():
    """The classifier, or None when none is set (or it can't classify)."""
    model_id = classifier_model_id()
    model = db.session.get(Model, model_id) if model_id else None
    return model if can_classify(model) else None


def set_classifier(model_id):
    """Set (or with None, clear) the classifier. Raises ValueError for a model
    that doesn't exist or can't classify. Returns (before, after) ids."""
    if model_id is not None:
        model = db.session.get(Model, model_id)
        if model is None:
            raise ValueError("That model doesn't exist.")
        if not can_classify(model):
            raise ValueError("That model can't be the classifier: Cloze can only ask Google models for "
                             "checked output so far.")
    before = classifier_model_id()
    row = AdminSettings.query.filter_by(setting_name=CLASSIFIER_SETTING).first()
    if row is None:
        row = AdminSettings(setting_name=CLASSIFIER_SETTING)
        db.session.add(row)
    row.setting_value = json.dumps(model_id) if model_id is not None else None
    return before, model_id


def mode_for(settings):
    """'record', 'alert' or None (off) for a study, from its effective
    settings (utils.settings_resolution.Settings). Off while no classifier is
    set, so no check is written that nothing could run."""
    mode = settings.study_value("safety_checks")   # the study's own: never an admin-wide default
    if mode not in ("record", "alert"):
        return None
    return mode if settings.get(CLASSIFIER_SETTING) else None
