"""What goes into a conversation's system prompt, read from where each part
is set: the researcher's feature flags (Settings, and the study's
instructions), the exercise's saved prompt and its own text, and the
participant's approved safety plan, and the exercise's guide when the team
lets the AI read it.

Both the stored prompt (ChatTemplate.get_system_prompt_sections, when a
conversation starts: services/exercise_versions.opening) and the
researcher's preview use this, so the preview shows exactly what a
conversation would get.
"""
from ..models import ProviderFeatureFlags, SafetyPlan


def custom_instructions(system_prompt, custom_text):
    """A saved prompt's text (unless it's a link to a built-in domain prompt),
    then any text written for the exercise. None when both are empty."""
    parts = []
    if system_prompt and system_prompt.content and not system_prompt.domain_prompt_id:
        # The saved prompt IS the custom prompt (e.g. the Ann & Alex protocol).
        parts.append(system_prompt.content)
    if custom_text and custom_text.strip():
        parts.append(custom_text.strip())
    return '\n\n'.join(parts) if parts else None


def layers_for(provider_id, *, patient_id=None, system_prompt=None, custom_text=None, guide=None):
    """compose_sections' keyword arguments for one researcher's exercise,
    and one participant's safety plan when patient_id is given."""
    flags = (ProviderFeatureFlags.query.filter_by(provider_id=provider_id).first()
             if provider_id else None)

    safety_plan = None
    if patient_id:
        plan = SafetyPlan.get_active_plan(patient_id)   # the same plan the participant's page shows
        if plan:
            safety_plan = plan.to_prompt_dict()

    return {
        # NULL flags mean "use the default".
        'is_clinical_use': flags.is_clinical_use if (flags and flags.is_clinical_use is not None) else True,
        'monitoring_disclosure': flags.monitoring_disclosure if flags else None,
        'persona_override': flags.persona_override if flags else None,
        'interaction_context_override': flags.system_context_override if flags else None,
        'domain_id': system_prompt.domain_prompt_id if system_prompt and system_prompt.domain_prompt_id else None,
        'custom_instructions': custom_instructions(system_prompt, custom_text),
        'safety_plan': safety_plan,
        'guide': (guide.title, guide.body_md) if guide is not None else None,
    }
