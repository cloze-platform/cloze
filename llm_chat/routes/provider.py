import json
import time
import secrets
from flask import Blueprint, render_template, jsonify, request, abort, redirect
from flask_login import current_user
from sqlalchemy import or_, and_
from sqlalchemy.exc import IntegrityError
from ..utils.decorators import role_required
from ..utils.passwords import validate_password
from ..utils.participant_ui import uses_v2
from ..extensions import db
from ..models import (User, Conversation, ProviderPatient, ProviderSettings,
                      ChatWindow, ChatTemplate, AuditLog, EscalationEvent, ProviderFeatureFlags, SystemPrompt,
                      StudyFlow, FlowPhase, FlowChat, FlowEnrollment, Model)
from ..models.settings import WRITING_INDICATORS
from ..utils.settings_resolution import get_effective_setting
from ..services.greeting import apply_greeting_fields
from ..services.study_pages import apply_study_message
from ..services.speakers import apply_cast_fields
from ..services.guides import apply_chat_guide_fields
from ..services import exercise_copies, final_message, need_help, reach, study_features, test_participants
from ..services.safety import levels as safety_levels, settings as safety_settings
from ..utils.prompt_access import checked_prompt_id

provider_bp = Blueprint("provider", __name__, url_prefix="")

@provider_bp.route("/provider/dashboard")
@role_required('provider', 'admin')
def provider_dashboard():
    return render_template("provider_dashboard.html")

@provider_bp.route("/provider/chat-windows")
@role_required('provider', 'admin')
def provider_chat_windows():
    return render_template("provider_chat_windows.html")

@provider_bp.route("/provider/chats")
@role_required('provider')
def provider_chats_page():
    return render_template("provider_chats.html")

@provider_bp.route("/provider/patient-progress")
@role_required('provider', 'admin')
def provider_patient_progress():
    patient_id = request.args.get('patient_id')
    if patient_id:
        return redirect('/provider/chats?patient_id=' + str(patient_id))
    return redirect('/provider/chats')

@provider_bp.route("/api/provider/patients")
@role_required('provider', 'admin')
def get_provider_patients():
    if current_user.is_admin():
        patients = User.query.filter_by(role='user').all()
    else:
        patient_ids = [pp.patient_id for pp in current_user.patients]
        patients = User.query.filter(User.id.in_(patient_ids)).all()

    def last_active_for(u: User):
        conv = u.conversations.order_by(Conversation.updated_at.desc()).first()
        return conv.updated_at if conv else None

    def visible_conversation_count(u: User):
        return Conversation.query.join(ChatWindow).filter(
            Conversation.user_id == u.id,
            ChatWindow.visible == True
        ).count()

    return jsonify([{
        'id': p.id,
        'username': p.username,
        'email': p.email,
        'conversation_count': visible_conversation_count(p),
        'last_active': last_active_for(p)
    } for p in patients])

@provider_bp.route("/api/provider/all-conversations")
@role_required('provider')
def get_all_provider_conversations():
    """Get all conversations AND unstarted templates across all patients."""
    patient_ids = [pp.patient_id for pp in current_user.patients]
    if not patient_ids:
        return jsonify([])

    # Build lookup maps
    patient_map = {p.id: p.username for p in User.query.filter(User.id.in_(patient_ids)).all()}

    # Get all windows for this provider
    windows = ChatWindow.query.filter_by(provider_id=current_user.id).all()
    window_map = {}
    for w in windows:
        window_map[w.id] = {
            'title': w.title,
            'status': w.compute_status(),
            'patient_id': w.patient_id,
            'flow_name': w.flow_name,
            'phase_label': w.phase_label,
        }

    # Get all started conversations
    conversations = Conversation.query.filter(
        Conversation.user_id.in_(patient_ids)
    ).order_by(Conversation.updated_at.desc()).all()

    # Track which template+patient combos have conversations
    started = set()
    result = []
    for c in conversations:
        if c.template_id:
            started.add((c.template_id, c.user_id))
        window = window_map.get(c.window_id, {})
        result.append({
            'id': c.id,
            'title': c.title or 'Untitled',
            'patient_id': c.user_id,
            'patient_name': patient_map.get(c.user_id, 'Unknown'),
            'model': c.model.name if c.model else None,
            'message_count': c.messages.count(),
            'created_at': c.created_at,
            'updated_at': c.updated_at,
            'window_title': window.get('title'),
            'window_status': window.get('status'),
            'flow_name': window.get('flow_name'),
            'phase_label': window.get('phase_label'),
            'is_started': True,
        })

    # Add unstarted templates as placeholder rows
    for w in windows:
        if not w.visible:
            continue
        templates = w.templates.filter_by(visible=True).all()
        for t in templates:
            if (t.id, w.patient_id) in started:
                continue
            ws = window_map.get(w.id, {})
            result.append({
                'id': None,
                'template_id': t.id,
                'title': t.title + ' (Not Started)',
                'patient_id': w.patient_id,
                'patient_name': patient_map.get(w.patient_id, 'Unknown'),
                'model': t.model.name if t.model else None,
                'message_count': 0,
                'created_at': w.created_at,
                'updated_at': None,
                'window_title': ws.get('title'),
                'window_status': ws.get('status'),
                'flow_name': ws.get('flow_name'),
                'phase_label': ws.get('phase_label'),
                'is_started': False,
            })

    # Sort: started conversations first (by updated_at desc), then unstarted
    result.sort(key=lambda x: (not x['is_started'], -(x['updated_at'] or x['created_at'] or 0)))
    return jsonify(result)


@provider_bp.route("/api/provider/patient/<int:patient_id>/conversations")
@role_required('provider', 'admin')
def get_patient_conversations(patient_id):
    if not current_user.can_access_patient(patient_id):
        abort(403)
    patient = db.get_or_404(User, patient_id)
    conversations = patient.conversations.order_by(Conversation.updated_at.desc()).all()
    return jsonify([{
        'id': c.id,
        'title': c.title or 'Untitled',
        'model': c.model.name,
        'created_at': c.created_at,
        'message_count': c.messages.count()
    } for c in conversations])

@provider_bp.route("/api/provider/settings", methods=['GET', 'POST'])
@role_required('provider', 'admin')
def provider_settings():
    if request.method == 'POST':
        data = request.json or {}
        patient_id = data.get('patient_id')

        if not current_user.can_access_patient(patient_id):
            abort(403)

        settings = ProviderSettings.query.filter_by(
            provider_id=current_user.id, patient_id=patient_id
        ).first()

        if not settings:
            settings = ProviderSettings(provider_id=current_user.id, patient_id=patient_id)
            db.session.add(settings)

        try:
            prompt_id = checked_prompt_id(current_user, data.get('system_prompt_id'), current=settings.system_prompt_id)
        except ValueError as e:
            db.session.rollback()
            return jsonify({'error': str(e)}), 400
        settings.allowed_models = json.dumps(data.get('allowed_models', []))
        settings.system_prompt_id = prompt_id
        settings.time_window_start = data.get('time_window_start')
        settings.time_window_end = data.get('time_window_end')
        settings.max_messages_per_day = data.get('max_messages_per_day')
        db.session.commit()
        return jsonify({'status': 'success'})

    # GET
    patient_id = request.args.get('patient_id')
    settings = ProviderSettings.query.filter_by(
        provider_id=current_user.id, patient_id=patient_id
    ).first()

    if settings:
        return jsonify({
            'allowed_models': json.loads(settings.allowed_models or '[]'),
            'system_prompt_id': settings.system_prompt_id,
            'time_window_start': settings.time_window_start,
            'time_window_end': settings.time_window_end,
            'max_messages_per_day': settings.max_messages_per_day,
        })
    return jsonify({})


# ── Patient creation & credential management ──────────────────

def audit_values(obj, fields):
    """The fields' values now, to compare after a change (audit_changes)."""
    return {field: getattr(obj, field) for field in fields}


def audit_changes(before, obj):
    """{field: [before, after]} for the fields of obj that changed since
    audit_values. The audit log keeps these, so the change log can say what
    each change was."""
    return {field: [old, getattr(obj, field)] for field, old in before.items() if getattr(obj, field) != old}


def _log_provider_action(action, target_type, target_id=None, details=None):
    entry = AuditLog(
        actor_id=current_user.id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        details=json.dumps(details) if details else None,
    )
    db.session.add(entry)


def _next_patient_identity(provider, kind='User'):
    """Return the next sequential de-identified (username, email) for this
    provider, guaranteed free of both username *and* email collisions.
    kind is 'User' for participants and 'Test' for test participants
    (<provider>Test01), so a test account reads as one wherever it's listed.

    Checking the email too is essential: a patient renamed before the
    email-sync fix can still hold a stale auto-generated email
    (e.g. ``<provider>User01@study.cloze.uk``) while no longer occupying that
    username. Generating purely from the next free username would then collide
    with that stale email on insert and raise IntegrityError.
    """
    prefix = provider.username + kind
    # `_` and `%` are LIKE wildcards, and provider usernames contain
    # underscores, so escape them to avoid over-matching unrelated accounts.
    escaped = prefix.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    existing = User.query.filter(
        User.username.like(escaped + '%', escape='\\'),
        User.role == 'user',
    ).all()
    max_num = 0
    for u in existing:
        suffix = u.username[len(prefix):]
        if suffix.isdigit():
            max_num = max(max_num, int(suffix))

    n = max_num + 1
    while True:
        username = f'{prefix}{n:02d}'
        email = f'{username}@study.cloze.uk'
        clash = User.query.filter(
            (User.username == username) | (User.email == email)
        ).first()
        if clash is None:
            return username, email
        n += 1


@provider_bp.route("/api/provider/patients", methods=['POST'])
@role_required('provider')
def create_patient():
    """Provider creates a new de-identified patient."""
    data = request.json or {}
    count = min(int(data.get('count', 1)), 50)  # Cap at 50 per request

    created = []
    try:
        for _ in range(count):
            username, email = _next_patient_identity(current_user)
            password = secrets.token_hex(16)

            user = User(
                username=username,
                email=email,
                role='user',
                created_by=current_user.id,
            )
            user.set_password(password)
            db.session.add(user)
            db.session.flush()  # Get the user ID and surface any unique clash now

            assignment = ProviderPatient(
                provider_id=current_user.id,
                patient_id=user.id,
                assigned_by=current_user.id,
            )
            db.session.add(assignment)

            _log_provider_action('patient_created', 'user', user.id, {
                'username': username,
            })

            created.append({
                'id': user.id,
                'username': username,
                'password': password,
            })

        db.session.commit()
    except IntegrityError:
        # A concurrent create grabbed the same username/email between our check
        # and commit. Roll back rather than returning a 500 HTML page (which the
        # frontend would fail to parse as JSON).
        db.session.rollback()
        return jsonify({
            'status': 'error',
            'error': 'Could not allocate participant credentials, please try again.',
        }), 409

    return jsonify({'status': 'success', 'patients': created}), 201


@provider_bp.route("/api/provider/patients/<int:patient_id>/reset-password", methods=['POST'])
@role_required('provider')
def reset_patient_password(patient_id):
    """Provider resets a patient's password. Returns the new password once."""
    if not current_user.can_access_patient(patient_id):
        abort(403)

    patient = db.get_or_404(User, patient_id)
    if not patient.is_patient():
        return jsonify({'error': 'User is not a patient'}), 400

    # Optional provider-chosen password; blank/omitted -> auto-generate.
    data = request.get_json(silent=True) or {}
    custom = (data.get('password') or '').strip()
    if custom:
        err = validate_password(custom)
        if err:
            return jsonify({'status': 'error', 'error': err}), 400
        password = custom
    else:
        password = secrets.token_hex(16)

    patient.set_password(password)

    _log_provider_action('password_reset', 'user', patient_id, {'custom': bool(custom)})
    db.session.commit()

    return jsonify({
        'status': 'success',
        'username': patient.username,
        'password': password,
    })


@provider_bp.route("/api/provider/patients/<int:patient_id>/rename", methods=['POST'])
@role_required('provider')
def rename_patient(patient_id):
    """Provider changes a patient's username."""
    if not current_user.can_access_patient(patient_id):
        abort(403)

    patient = db.get_or_404(User, patient_id)
    if not patient.is_patient():
        return jsonify({'error': 'User is not a patient'}), 400

    data = request.json or {}
    new_username = (data.get('username') or '').strip()
    if not new_username:
        return jsonify({'error': 'Username is required'}), 400
    if len(new_username) < 3:
        return jsonify({'error': 'Username must be at least 3 characters'}), 400

    existing = User.query.filter_by(username=new_username).first()
    if existing and existing.id != patient_id:
        return jsonify({'error': 'Username already taken'}), 409

    old_username = patient.username
    patient.username = new_username
    # Keep email in sync to avoid unique constraint collisions on future patient creation
    patient.email = f'{new_username}@study.cloze.uk'

    _log_provider_action('rename_patient', 'user', patient_id,
                         {'from': old_username, 'to': new_username})
    db.session.commit()

    return jsonify({'status': 'success', 'username': new_username})


# ── Provider settings page ────────────────────────────────────

@provider_bp.route("/provider/settings")
@role_required('provider')
def provider_settings_page():
    # The closed-hours mode only affects the redesigned participant pages.
    return render_template("provider_settings.html", participant_ui_v2=uses_v2())


@provider_bp.route("/api/provider/my-flags", methods=['GET'])
@role_required('provider')
def get_my_flags():
    """Provider reads their own feature flags (admin-set + editable content)."""
    flags = ProviderFeatureFlags.query.filter_by(provider_id=current_user.id).first()
    classifier = safety_settings.classifier_model()
    return jsonify({
        'is_clinical_use': get_effective_setting('is_clinical_use', current_user.id, True),
        'require_safety_plan': study_features.enabled(study_features.SAFETY_PLAN, current_user.id),
        'enable_nlp_report': get_effective_setting('enable_nlp_report', current_user.id, True),
        'allow_custom_prompts': get_effective_setting('allow_custom_prompts', current_user.id, True),
        'max_turns_per_conversation': get_effective_setting('max_turns_per_conversation', current_user.id, None),
        'safety_disclaimer_text': flags.safety_disclaimer_text if flags else None,
        'system_context_override': flags.system_context_override if flags else None,
        'monitoring_disclosure': flags.monitoring_disclosure if flags else None,
        'persona_override': flags.persona_override if flags else None,
        'study_message': flags.study_message if flags else None,
        # CLOZE-Guard v0
        'guard_enabled': bool(flags.guard_enabled) if flags else False,
        'guard_keywords': _json_list(flags.guard_keywords if flags else None),
        'guard_notify_email': flags.guard_notify_email if flags else None,
        'access_hours_enabled': bool(flags.access_hours_enabled) if flags else False,
        'access_hours_start': flags.access_hours_start if flags else None,
        'access_hours_end': flags.access_hours_end if flags else None,
        'access_hours_timezone': (flags.access_hours_timezone if flags else None) or 'America/New_York',
        'access_hours_days': _json_list(flags.access_hours_days if flags else None),
        'access_hours_mode': (flags.access_hours_mode if flags else None) or 'lock',
        'greeting_text': flags.greeting_text if flags else None,
        'greeting_asset': flags.greeting_asset.to_dict() if (flags and flags.greeting_asset) else None,
        'need_help': need_help.load(flags.need_help) if flags else None,
        'writing_indicator': (flags.writing_indicator if flags else None) or WRITING_INDICATORS[0],
        # Safety checks (services/safety). The classifier is an admin's choice.
        'safety_checks': (flags.safety_checks if flags else None) or 'off',
        'safety_alert_level': (flags.safety_alert_level if flags else None) or safety_levels.DEFAULT_ALERT_LEVEL,
        'safety_alert_levels': [{'value': v, 'label': safety_levels.LEVEL_LABELS[v]}
                                for v in safety_levels.ALERT_LEVELS],
        'safety_classifier': classifier.name if classifier else None,
        'safety_classifier_provider': (safety_settings.COMPANIES.get(classifier.provider, classifier.provider)
                                       if classifier else None),
        # What the study turns on or off, within the admin's switches (services/study_features.py).
        'study_features': {f.column: study_features.state(f, current_user.id) for f in study_features.FEATURES},
        'videos_allowed': study_features.videos_allowed(),
    })


def _json_list(raw):
    """Parse a JSON-array column into a Python list; [] on anything unparseable."""
    if not raw:
        return []
    try:
        val = json.loads(raw)
        return val if isinstance(val, list) else []
    except (TypeError, ValueError):
        return []


# Cloze's own prompt layers, as Settings lists them (read-only): what each
# does, in plain words, and when it's included (prompts/composer.py).
CLOZE_LAYERS = {
    'forbidden_content': "Topics the AI won't engage with, whatever the study.",
    'ai_honesty': "It says it's an AI, and never claims to be a person.",
    'crisis_protocols': 'What it does if someone may be at risk.',
    'platform_context': "That it's part of a research study on Cloze.",
    'persona_guardrails': "Limits on any persona: no dependency, no pretend relationship, no promises it can't keep.",
    'clinical_safety': 'No diagnosis, treatment or medication advice.',
    'pii_protection': "It doesn't ask for names, addresses or contact details.",
}


def _cloze_layers():
    """[{id, name, about, when, included, content}] in the order they're
    composed, for this researcher."""
    from prompts.registry import PromptRegistry
    registry = PromptRegistry.instance()
    clinical = get_effective_setting('is_clinical_use', current_user.id, True)
    layers = [(p, 'Always', True) for p in registry.get_universal_prompts()]
    layers.append((registry.get_study_context_prompt('clinical_safety'),
                   'For clinical studies. ' + ('On for your account.' if clinical else 'Off for your account.')
                   + ' Your admin sets this.', bool(clinical)))
    layers.append((registry.get_study_context_prompt('pii_protection'),
                   'Unless the participant has an approved safety plan, which needs personal details.', True))
    return [{'id': p.id, 'name': p.name, 'about': CLOZE_LAYERS.get(p.id, p.description), 'when': when,
             'included': included, 'content': p.content} for p, when, included in layers if p is not None]


@provider_bp.route("/api/provider/content-defaults", methods=['GET'])
@role_required('provider')
def get_content_defaults():
    """The defaults Settings shows: the persona and interaction context,
    the safety disclaimer, and Cloze's own prompt layers (cloze_layers)."""
    from prompts.registry import PromptRegistry
    registry = PromptRegistry.instance()

    # Get default overridable prompt content
    persona_default = ''
    interaction_context_default = ''
    default_persona = registry.get_default_prompt('default_persona')
    if default_persona:
        persona_default = default_persona.content
    default_context = registry.get_default_prompt('default_interaction_context')
    if default_context:
        interaction_context_default = default_context.content

    # Default disclaimer HTML (the hardcoded modal body content)
    disclaimer_default = """<p class="mb-4 text-sm leading-relaxed text-stone-700">
  This conversation partner is designed for general discussion and support between your regular sessions.
  It is <strong>NOT</strong> a substitute for emergency services or crisis intervention.
</p>
<div class="rounded-lg border-l-4 border-amber-400 bg-amber-50 p-4 my-5">
  <h3 class="flex items-center gap-1.5 text-sm font-semibold text-amber-800 mb-2">Crisis Support</h3>
  <p class="text-sm text-amber-900 mb-2">If you are experiencing a mental health crisis, please:</p>
  <ul class="list-disc pl-5 text-sm text-amber-900 space-y-1">
    <li>Call <strong>988</strong> (Suicide &amp; Crisis Lifeline)</li>
    <li>Call <strong>911</strong> for immediate emergency assistance</li>
    <li>Contact your provider directly</li>
  </ul>
</div>
<div class="rounded-lg border-l-4 border-red-500 bg-red-50 p-4 my-5">
  <h3 class="flex items-center gap-1.5 text-sm font-semibold text-red-900 mb-2">Required Reporting</h3>
  <p class="text-sm text-red-900">
    For your safety, if you express active suicidal or homicidal thoughts with specific means or plans,
    we are required to notify your provider and may contact local authorities.
  </p>
</div>
<p class="text-sm text-stone-500 leading-relaxed mt-5">
  This conversation partner is here to support you between sessions, but it cannot provide clinical
  treatment or emergency intervention.
</p>
<div class="mt-5 pt-5 border-t border-stone-200">
  <label class="flex items-start gap-2.5 cursor-pointer select-none">
    <input type="checkbox" id="safetyAcknowledge" class="mt-0.5 h-4 w-4 cursor-pointer rounded border-stone-300 text-cloze-indigo focus:ring-cloze-indigo">
    <span class="text-sm text-stone-700">I understand this information and agree to use this conversation partner for general discussion only, not for clinical treatment or emergencies.</span>
  </label>
</div>"""

    return jsonify({
        'disclaimer_default': disclaimer_default,
        'persona_default': persona_default,
        'interaction_context_default': interaction_context_default,
        'system_context_default': interaction_context_default,  # backwards compat
        'cloze_layers': _cloze_layers(),
    })


@provider_bp.route("/api/provider/my-flags", methods=['PUT'])
@role_required('provider')
def update_my_flags():
    """Provider updates their editable content fields."""
    data = request.json or {}
    flags = ProviderFeatureFlags.query.filter_by(provider_id=current_user.id).first()
    if not flags:
        flags = ProviderFeatureFlags(provider_id=current_user.id)
        db.session.add(flags)
    before = audit_values(flags, ('system_context_override', 'persona_override', 'monitoring_disclosure',
                                  'writing_indicator', 'safety_checks', 'safety_alert_level', 'study_message',
                                  *study_features.BY_COLUMN))

    editable = ['safety_disclaimer_text', 'system_context_override', 'monitoring_disclosure', 'persona_override',
                'guard_notify_email', 'access_hours_start', 'access_hours_end', 'access_hours_timezone']
    for key in editable:
        if key in data:
            setattr(flags, key, data[key] or None)

    # Booleans: store explicit True/False (None only when absent)
    for key in ('guard_enabled', 'access_hours_enabled'):
        if key in data:
            setattr(flags, key, bool(data[key]))

    # JSON-array fields: accept a list, store as JSON string (None when empty)
    for key in ('guard_keywords', 'access_hours_days'):
        if key in data:
            val = data[key]
            if isinstance(val, list) and val:
                setattr(flags, key, json.dumps(val))
            else:
                setattr(flags, key, None)

    if 'access_hours_mode' in data:
        if data['access_hours_mode'] not in ('lock', 'read_only'):
            db.session.rollback()
            return jsonify({'error': "access_hours_mode must be 'lock' or 'read_only'"}), 400
        flags.access_hours_mode = data['access_hours_mode']

    if 'writing_indicator' in data:
        if data['writing_indicator'] not in WRITING_INDICATORS:
            db.session.rollback()
            return jsonify({'error': f"writing_indicator must be one of {', '.join(WRITING_INDICATORS)}"}), 400
        flags.writing_indicator = data['writing_indicator']

    if 'safety_checks' in data:
        if data['safety_checks'] not in safety_settings.MODES:
            db.session.rollback()
            return jsonify({'error': f"safety_checks must be one of {', '.join(safety_settings.MODES)}"}), 400
        if data['safety_checks'] != 'off' and safety_settings.classifier_model() is None:
            db.session.rollback()
            return jsonify({'error': "Safety checks need a classifier, and none is set yet. "
                                     "An admin chooses one in Settings."}), 400
        flags.safety_checks = None if data['safety_checks'] == 'off' else data['safety_checks']
    if 'safety_alert_level' in data:
        if data['safety_alert_level'] not in safety_levels.ALERT_LEVELS:
            db.session.rollback()
            return jsonify({'error': f"safety_alert_level must be one of {', '.join(safety_levels.ALERT_LEVELS)}"}), 400
        flags.safety_alert_level = data['safety_alert_level']

    try:
        apply_greeting_fields(flags, data, current_user)
        need_help.apply_default(flags, data)
        apply_study_message(flags, data, current_user)
        for feature in study_features.FEATURES:
            if feature.column in data:
                setattr(flags, feature.column,
                        study_features.check_choice(feature, data[feature.column], current_user.id))
    except ValueError as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400

    details = {k: data[k] for k in data if k in editable
               or k in ('guard_enabled', 'access_hours_enabled', 'guard_keywords', 'access_hours_days',
                        'access_hours_mode', 'greeting_text', 'greeting_asset_id', 'need_help',
                        'writing_indicator', 'safety_checks', 'safety_alert_level', *study_features.BY_COLUMN)}
    # What the AI is told, before and after (the change log shows these).
    changes = audit_changes(before, flags)
    if changes:
        details['changes'] = changes
    _log_provider_action('update_provider_content', 'provider_feature_flags', current_user.id, details)
    db.session.commit()
    return jsonify({'status': 'success'})


# ── CLOZE-Guard: escalation events (provider-scoped) ──────────

@provider_bp.route("/api/provider/escalation-events", methods=['GET'])
@role_required('provider')
def get_provider_escalation_events():
    """Provider reads escalation events for their own patients."""
    query = EscalationEvent.query.filter_by(provider_id=current_user.id)
    status_filter = request.args.get('status')
    if status_filter:
        query = query.filter_by(status=status_filter)
    events = query.order_by(
        db.case(
            (EscalationEvent.severity == 'critical', 0),
            (EscalationEvent.severity == 'warning', 1),
            else_=2,
        ),
        EscalationEvent.created_at.desc(),
    ).all()
    return jsonify([e.to_dict() for e in events])


@provider_bp.route("/api/provider/escalation-events/<int:event_id>/acknowledge", methods=['POST'])
@role_required('provider')
def acknowledge_provider_escalation(event_id):
    """Provider acknowledges/resolves an event for one of their own patients."""
    event = db.get_or_404(EscalationEvent, event_id)
    if event.provider_id != current_user.id:
        abort(403)
    data = request.json or {}
    new_status = data.get('status', 'acknowledged')
    event.status = new_status
    if new_status == 'acknowledged':
        event.acknowledged_by = current_user.id
        event.acknowledged_at = time.time()
    _log_provider_action('escalation_acknowledged', 'escalation_event', event_id, {'status': new_status})
    db.session.commit()
    return jsonify({'status': 'success'})


# ── Provider prompt management ────────────────────────────────

@provider_bp.route("/api/provider/prompts", methods=['GET'])
@role_required('provider')
def get_provider_prompts():
    """The prompts this researcher saved, each with the exercises that use
    it as their instructions (used_in)."""
    prompts = SystemPrompt.query.filter(SystemPrompt.created_by == current_user.id,
                                        SystemPrompt.deleted_at.is_(None)).all()
    used = {}
    rows = (db.session.query(FlowChat.system_prompt_id, FlowChat.id, FlowChat.title)
            .join(FlowPhase, FlowChat.phase_id == FlowPhase.id)
            .join(StudyFlow, FlowPhase.flow_id == StudyFlow.id)
            .filter(StudyFlow.provider_id == current_user.id, FlowChat.system_prompt_id.isnot(None))
            .order_by(FlowChat.title).all())
    for prompt_id, chat_id, title in rows:
        used.setdefault(prompt_id, []).append({'chat_id': chat_id, 'title': title})
    return jsonify([{
        'id': p.id,
        'name': p.name,
        'content': p.content,
        'visible': p.visible,
        # Hidden by an admin: kept, but not offered (in Study Design's picker either).
        'hidden': p.status == SystemPrompt.HIDDEN,
        'created_at': p.created_at,
        'used_in': used.get(p.id, []),
    } for p in prompts])


@provider_bp.route("/api/provider/prompts", methods=['POST'])
@role_required('provider')
def create_provider_prompt():
    """Provider creates a custom system prompt."""
    if not get_effective_setting('allow_custom_prompts', current_user.id, True):
        return jsonify({'error': 'Custom prompts are not enabled for your account'}), 403

    data = request.json or {}
    name = data.get('name', '').strip()
    content = data.get('content', '').strip()
    if not name:
        return jsonify({'error': 'Prompt name is required'}), 400

    prompt = SystemPrompt(
        name=name,
        content=content,
        created_by=current_user.id,
        visible=True,
    )
    db.session.add(prompt)
    db.session.flush()
    _log_provider_action('prompt_created', 'system_prompt', prompt.id, {'name': name})
    db.session.commit()
    return jsonify({'id': prompt.id, 'name': prompt.name}), 201


@provider_bp.route("/api/provider/prompts/<int:prompt_id>", methods=['PUT'])
@role_required('provider')
def update_provider_prompt(prompt_id):
    """Provider edits a prompt they created."""
    prompt = db.get_or_404(SystemPrompt, prompt_id)
    if prompt.created_by != current_user.id:
        abort(403)

    data = request.json or {}
    if 'name' in data:
        prompt.name = data['name'].strip()
    if 'content' in data:
        prompt.content = data['content'].strip()
    _log_provider_action('prompt_updated', 'system_prompt', prompt_id)
    db.session.commit()
    return jsonify({'status': 'success'})


@provider_bp.route("/api/provider/prompts/<int:prompt_id>", methods=['DELETE'])
@role_required('provider')
def delete_provider_prompt(prompt_id):
    """Provider soft-deletes a prompt they created."""
    prompt = db.get_or_404(SystemPrompt, prompt_id)
    if prompt.created_by != current_user.id:
        abort(403)

    prompt.delete(current_user)
    _log_provider_action('prompt_deleted', 'system_prompt', prompt_id)
    db.session.commit()
    return jsonify({'status': 'success'})


# ── Study Flows ───────────────────────────────────────────────

@provider_bp.route("/provider/study-design")
@role_required('provider')
def study_design_page():
    """The Study Design screen: the study as one outline (routes/study.py)."""
    return render_template("study_design.html")


@provider_bp.route("/provider/study-design/classic")
@role_required('provider')
def study_design_classic_page():
    """The flow-by-flow page the outline replaces, kept for one release."""
    return render_template("study_design_classic.html")


@provider_bp.route("/api/provider/flows", methods=['GET'])
@role_required('provider')
def get_flows():
    """Get all flows for the current provider. Auto-creates 'Always Available' if none exist."""
    flows = StudyFlow.query.filter_by(provider_id=current_user.id).all()
    if not flows:
        default_flow = StudyFlow(
            provider_id=current_user.id,
            name='Always Available',
            flow_type='always',
        )
        db.session.add(default_flow)
        db.session.flush()
        phase = FlowPhase(flow_id=default_flow.id, name=FlowPhase.DEFAULT_ALWAYS_NAME,
                          start_day=0, end_day=None, order_index=0)
        db.session.add(phase)
        db.session.commit()
        flows = [default_flow]
    return jsonify([f.to_dict() for f in flows])


@provider_bp.route("/api/provider/flows", methods=['POST'])
@role_required('provider')
def create_flow():
    """Create a new study flow."""
    data = request.json or {}
    flow_type = data.get('flow_type', '')
    try:
        name = _text(data, 'name', 200, required='Name is required')
        cadence_days = _whole_number(data, 'cadence_days', 1, MAX_DAYS)
        cycle_count = _whole_number(data, 'cycle_count', 1, MAX_CYCLES)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    if flow_type not in ('always', 'phased', 'recurring'):
        return jsonify({'error': 'flow_type must be always, phased, or recurring'}), 400

    flow = StudyFlow(
        provider_id=current_user.id,
        name=name,
        flow_type=flow_type,
        cadence_days=cadence_days,
        cycle_count=cycle_count,
        report_config=json.dumps(data.get('report_config')) if data.get('report_config') else None,
    )
    db.session.add(flow)
    db.session.flush()

    # For 'always' and 'recurring', auto-create a default phase
    if flow_type == 'always':
        phase = FlowPhase(flow_id=flow.id, name=FlowPhase.DEFAULT_ALWAYS_NAME, start_day=0, end_day=None, order_index=0)
        db.session.add(phase)
    elif flow_type == 'recurring':
        phase = FlowPhase(flow_id=flow.id, name='Each Cycle', start_day=0,
                          end_day=cadence_days or 7, order_index=0)
        db.session.add(phase)

    _log_provider_action('flow_created', 'study_flow', flow.id, {'name': name, 'type': flow_type})
    db.session.commit()
    return jsonify(flow.to_dict()), 201


@provider_bp.route("/api/provider/flows/<int:flow_id>", methods=['GET'])
@role_required('provider')
def get_flow(flow_id):
    """Get a single flow with full detail."""
    flow = db.get_or_404(StudyFlow, flow_id)
    if flow.provider_id != current_user.id:
        abort(404)   # another researcher's: as if it didn't exist

    result = flow.to_dict()
    result['enrollments'] = [e.to_dict() for e in flow.enrollments]
    return jsonify(result)


@provider_bp.route("/api/provider/flows/<int:flow_id>", methods=['PUT'])
@role_required('provider')
def update_flow(flow_id):
    """Update flow metadata."""
    flow = db.get_or_404(StudyFlow, flow_id)
    if flow.provider_id != current_user.id:
        abort(404)   # another researcher's: as if it didn't exist

    data = request.json or {}
    before = audit_values(flow, ('name', 'cadence_days', 'cycle_count', 'report_config'))
    try:
        if 'name' in data:
            flow.name = _text(data, 'name', 200, required='Name is required')
        if 'cadence_days' in data:
            flow.cadence_days = _whole_number(data, 'cadence_days', 1, MAX_DAYS)
        if 'cycle_count' in data:
            flow.cycle_count = _whole_number(data, 'cycle_count', 1, MAX_CYCLES)
    except ValueError as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400
    if 'report_config' in data:
        flow.report_config = json.dumps(data['report_config']) if data['report_config'] else None

    changes = audit_changes(before, flow)
    if changes:
        _log_provider_action('flow_updated', 'study_flow', flow.id, {'changes': changes})
    db.session.commit()
    return jsonify(flow.to_dict())


@provider_bp.route("/api/provider/flows/<int:flow_id>", methods=['DELETE'])
@role_required('provider')
def delete_flow(flow_id):
    """Delete a flow (only if no patients are enrolled)."""
    flow = db.get_or_404(StudyFlow, flow_id)
    if flow.provider_id != current_user.id:
        abort(404)   # another researcher's: as if it didn't exist
    # Deletion stays blocked once anyone has ever been enrolled, withdrawn
    # participants included. Their windows carry a flow_id FK to this row and
    # their reports resolve through the enrollment, so deleting the flow would
    # orphan both. Withdrawing everyone retires a flow without destroying data.
    # Test participants are in every flow; they don't keep one from going.
    test_participants.detach_from_flow(flow)
    if flow.enrollments:
        if any(e.is_active for e in flow.enrollments):
            return jsonify({'error': 'Cannot delete a flow with enrolled patients'}), 400
        return jsonify({'error': 'Cannot delete a flow with withdrawn participants — '
                                 'their conversations and reports are still linked to it'}), 400

    _log_provider_action('flow_deleted', 'study_flow', flow_id, {'name': flow.name})
    db.session.delete(flow)
    db.session.commit()
    return jsonify({'status': 'success'})


# ── Flow Phases ───────────────────────────────────────────────

MAX_DAYS = 3650      # ten years: anything longer is a typing mistake
MAX_CYCLES = 520
MAX_TURNS = 1000


def _whole_number(data, key, low, high):
    """data[key] as a whole number from low to high, or None when it's null.
    ValueError when it's anything else (true and false aren't numbers)."""
    value = data.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f'{key} must be a whole number from {low} to {high}.')
    return value


def _text(data, key, limit, required=None):
    """data[key] stripped, or None when it's null or blank. ValueError when
    it isn't text, is too long, or is blank and required (the message)."""
    value = data.get(key)
    if value is not None and not isinstance(value, str):
        raise ValueError(f'{key} must be text.')
    value = (value or '').strip()
    if len(value) > limit:
        raise ValueError(f'{key} can be at most {limit} characters.')
    if not value and required:
        raise ValueError(required)
    return value or None


def _phase_days(flow, data, start_day, end_day):
    """(start_day, end_day) for a group, from the request over the current
    values. Days belong to dated groups only (phased flows): from day 0, and
    an end, when there is one, after the start."""
    if 'start_day' not in data and 'end_day' not in data:
        return start_day, end_day
    if flow.flow_type != 'phased':
        raise ValueError('Only groups in a dated flow have days.')
    if 'start_day' in data:
        start_day = _whole_number(data, 'start_day', 0, MAX_DAYS)
        if start_day is None:
            raise ValueError('start_day must be a whole number from 0 to %d.' % MAX_DAYS)
    if 'end_day' in data:
        end_day = _whole_number(data, 'end_day', 1, MAX_DAYS)
    if end_day is not None and end_day <= (start_day or 0):
        raise ValueError('A group has to end after the day it starts.')
    return start_day, end_day


def _chat_fields(data):
    """The plain fields of an exercise from the request, checked: title,
    purpose, custom_system_prompt, max_messages (a number of turns; 0 or
    null is no limit) and order_index. Only the keys present are returned.
    ValueError with a message safe to show."""
    clean = {}
    if 'title' in data:
        clean['title'] = _text(data, 'title', 200, required='Give the exercise a title.')
    if 'purpose' in data:
        clean['purpose'] = _text(data, 'purpose', 2000)
    if 'custom_system_prompt' in data:
        value = data['custom_system_prompt']
        if value is not None and not isinstance(value, str):
            raise ValueError('custom_system_prompt must be text.')
        clean['custom_system_prompt'] = value
    if 'max_messages' in data:
        clean['max_messages'] = _whole_number(data, 'max_messages', 0, MAX_TURNS) or None
    if 'order_index' in data:
        clean['order_index'] = _whole_number(data, 'order_index', 0, 100_000) or 0
    return clean


def _phase_text(data, key, limit, required=False):
    """A phase's name or description from the request, stripped. None when
    absent or blank (and not required). ValueError when it's not text, too
    long, or required and blank."""
    value = data.get(key)
    if value is None:
        value = ''
    if not isinstance(value, str):
        raise ValueError(f'{key} must be text.')
    value = value.strip()
    if len(value) > limit:
        raise ValueError(f'{key} can be at most {limit} characters.')
    if not value:
        if required:
            raise ValueError('Give the group a name.')
        return None
    return value


@provider_bp.route("/api/provider/flows/<int:flow_id>/phases", methods=['POST'])
@role_required('provider')
def create_phase(flow_id):
    """Add a phase to a flow: a dated phase in a phased flow, or another group
    in an always-available one. Recurring flows repeat their one phase, so
    they can't have more."""
    flow = db.get_or_404(StudyFlow, flow_id)
    if flow.provider_id != current_user.id:
        abort(404)   # another researcher's: as if it didn't exist
    if flow.flow_type == 'recurring':
        return jsonify({'error': 'A recurring flow repeats one group; it can\'t have more.'}), 400

    data = request.json or {}
    try:
        name = _phase_text({'name': data.get('name', 'New group')}, 'name', FlowPhase.NAME_LIMIT, required=True)
        description = _phase_text(data, 'description', FlowPhase.DESCRIPTION_LIMIT)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400

    try:
        start_day, end_day = _phase_days(flow, data, 0, None)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    phase = add_phase(flow, name, description, start_day, end_day)
    db.session.commit()
    return jsonify(phase.to_dict()), 201


def named_by_flow(flow):
    """Whether participants see this flow's groups under the flow's name, not
    each group's (as participant_nav names them): a recurring flow, or an
    always-available flow with one group."""
    return flow.flow_type == 'recurring' or (flow.flow_type == 'always' and len(flow.phases) <= 1)


def hidden_value(data, default=False):
    """data['hidden'] (whether the research team hides a group or exercise
    from participants), or default when it isn't given. ValueError unless
    it's true or false."""
    value = data.get('hidden', default)
    if not isinstance(value, bool):
        raise ValueError('hidden must be true or false.')
    return value


def add_phase(flow, name, description=None, start_day=0, end_day=None, hidden=False):
    """Add a group at the end of a flow. Logged; not committed."""
    # An always-available flow with one group shows it under the flow's name.
    # Adding a second makes each group show its own name, so give the first
    # one, still called by its automatic default, the name participants
    # already know it by.
    if (flow.flow_type == 'always' and len(flow.phases) == 1
            and flow.phases[0].name == FlowPhase.DEFAULT_ALWAYS_NAME):
        flow.phases[0].name = flow.name
    max_order = max([p.order_index or 0 for p in flow.phases], default=-1)
    phase = FlowPhase(flow_id=flow.id, name=name, description=description, start_day=start_day,
                      end_day=end_day, order_index=max_order + 1, hidden=hidden)
    db.session.add(phase)
    db.session.flush()
    _log_provider_action('phase_created', 'flow_phase', phase.id,
                         {'flow_id': flow.id, 'name': name, 'hidden': hidden})
    return phase


@provider_bp.route("/api/provider/phases/<int:phase_id>", methods=['PUT'])
@role_required('provider')
def update_phase(phase_id):
    """Update a phase: its name, the line on its card, its days, and whether
    it's hidden from participants."""
    phase = db.get_or_404(FlowPhase, phase_id)
    if phase.flow.provider_id != current_user.id:
        abort(404)   # another researcher's: as if it didn't exist

    data = request.json or {}
    before = audit_values(phase, ('name', 'description', 'start_day', 'end_day', 'hidden'))
    try:
        if 'hidden' in data:
            phase.hidden = hidden_value(data)
        if 'name' in data:
            phase.name = _phase_text(data, 'name', FlowPhase.NAME_LIMIT, required=True)
            # Participants see this group under its flow's name: rename that too.
            if named_by_flow(phase.flow) and phase.flow.name != phase.name:
                before['flow_name'] = phase.flow.name
                phase.flow.name = phase.name
        if 'description' in data:
            phase.description = _phase_text(data, 'description', FlowPhase.DESCRIPTION_LIMIT)
        if 'start_day' in data or 'end_day' in data:
            phase.start_day, phase.end_day = _phase_days(phase.flow, data, phase.start_day, phase.end_day)
    except ValueError as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400

    flow_name_before = before.pop('flow_name', None)
    changes = audit_changes(before, phase)
    if flow_name_before is not None:
        changes['flow_name'] = [flow_name_before, phase.flow.name]
    if changes:
        _log_provider_action('phase_updated', 'flow_phase', phase.id, {'changes': changes})
    db.session.commit()
    return jsonify(phase.to_dict())


@provider_bp.route("/api/provider/flows/<int:flow_id>/phase-order", methods=['PUT'])
@role_required('provider')
def reorder_phases(flow_id):
    """Put a flow's groups in a new order: {"phase_ids": [...]}, every phase
    of the flow exactly once. Participants' menus follow at once."""
    flow = db.get_or_404(StudyFlow, flow_id)
    if flow.provider_id != current_user.id:
        abort(404)   # another researcher's: as if it didn't exist

    ids = (request.json or {}).get('phase_ids')
    current = sorted(p.id for p in flow.phases)
    if (not isinstance(ids, list) or any(not isinstance(i, int) or isinstance(i, bool) for i in ids)
            or sorted(ids) != current):
        return jsonify({'error': 'phase_ids must list each of this flow\'s groups once.'}), 400

    by_id = {p.id: p for p in flow.phases}
    for index, phase_id in enumerate(ids):
        by_id[phase_id].order_index = index
    _log_provider_action('phases_reordered', 'study_flow', flow.id, {'phase_ids': ids})
    db.session.commit()
    db.session.refresh(flow)
    return jsonify(flow.to_dict())


@provider_bp.route("/api/provider/phases/<int:phase_id>", methods=['DELETE'])
@role_required('provider')
def delete_phase(phase_id):
    """Delete a phase and its chats. Participants who have the group stop
    seeing it: their windows from it are hidden, and with them everything in
    them. The windows and their conversations stay, as the study's record."""
    phase = db.get_or_404(FlowPhase, phase_id)
    if phase.flow.provider_id != current_user.id:
        abort(404)   # another researcher's: as if it didn't exist

    _unlink_templates([c.id for c in phase.chats])
    # Only the link to the phase goes: Postgres enforces the foreign key, so
    # without this the delete fails.
    hidden = ChatWindow.query.filter_by(phase_id=phase.id).update({'phase_id': None, 'visible': False},
                                                                  synchronize_session=False)
    _log_provider_action('phase_deleted', 'flow_phase', phase.id, {'phase': phase.to_dict(), 'windows_hidden': hidden})
    db.session.delete(phase)
    db.session.commit()
    return jsonify({'status': 'success'})


# ── Flow Chats ────────────────────────────────────────────────

NO_MODEL = 'Choose a model for this chat.'

# An exercise's settings the audit log records before and after a change.
CHAT_AUDIT_FIELDS = ('title', 'purpose', 'model_id', 'system_prompt_id', 'custom_system_prompt', 'max_messages',
                     'order_index', 'greeting_text', 'greeting_asset_id', 'speaker_ids', 'main_speaker_id',
                     'guide_id', 'guide_opens_on_start', 'guide_to_model', 'need_help_mode', 'need_help',
                     'final_phrase', 'hidden')


def _existing_model_id(value):
    """value as the id of a model that exists, or None. A chat can't be saved
    without one (the column is NOT NULL), so a bad value is a 400, not a 500."""
    if isinstance(value, bool):
        return None
    try:
        model_id = int(value)
    except (TypeError, ValueError):
        return None
    return model_id if db.session.get(Model, model_id) else None


@provider_bp.route("/api/provider/phases/<int:phase_id>/chats", methods=['POST'])
@role_required('provider')
def create_flow_chat(phase_id):
    """Add a chat to a phase. hidden: true hides it from participants until
    the team shows it (Study Design asks for this)."""
    phase = db.get_or_404(FlowPhase, phase_id)
    if phase.flow.provider_id != current_user.id:
        abort(404)   # another researcher's: as if it didn't exist

    data = request.json or {}
    model_id = _existing_model_id(data.get('model_id'))
    if model_id is None:
        return jsonify({'error': NO_MODEL}), 400
    max_order = max([c.order_index for c in phase.chats], default=-1)
    try:
        prompt_id = checked_prompt_id(current_user, data.get('system_prompt_id'))
        fields = _chat_fields({'title': 'New Chat', **{k: v for k, v in data.items() if k != 'order_index'}})
        hidden = hidden_value(data)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    can_set_custom_prompts = get_effective_setting('allow_custom_prompts', current_user.id, True)

    chat = FlowChat(
        phase_id=phase_id,
        title=fields['title'],
        purpose=fields.get('purpose'),
        model_id=model_id,
        system_prompt_id=prompt_id,
        custom_system_prompt=fields.get('custom_system_prompt') if can_set_custom_prompts else None,
        max_messages=fields.get('max_messages'),
        order_index=max_order + 1,
        hidden=hidden,
    )
    try:
        apply_greeting_fields(chat, data, current_user)
        apply_cast_fields(chat, data, current_user)
        apply_chat_guide_fields(chat, data, current_user)
        need_help.apply_chat_fields(chat, data)
        final_message.apply_chat_fields(chat, data)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    db.session.add(chat)
    db.session.flush()

    # phase.chats was loaded above for max_order and won't contain the new row
    # (we set phase_id directly rather than going through the backref), so drop
    # it — the backfill re-reads the collection when generating a fresh window.
    db.session.expire(phase, ['chats'])

    # An always-available flow can be enrolled into before it has any chats;
    # push this one out to anyone already on the roster.
    backfilled = _backfill_chat_to_enrollments(phase.flow, phase, chat)

    _log_provider_action('flow_chat_created', 'flow_chat', chat.id, {'chat': chat.to_dict(), 'backfilled': backfilled})
    db.session.commit()
    result = chat.to_dict()
    result['backfilled_enrollments'] = backfilled
    return jsonify(result), 201


@provider_bp.route("/api/provider/chats/<int:chat_id>", methods=['PUT'])
@role_required('provider')
def update_flow_chat(chat_id):
    """Update a chat."""
    chat = db.get_or_404(FlowChat, chat_id)
    if chat.phase.flow.provider_id != current_user.id:
        abort(404)   # another researcher's: as if it didn't exist

    data = request.json or {}
    before = audit_values(chat, CHAT_AUDIT_FIELDS)
    if 'model_id' in data:
        model_id = _existing_model_id(data['model_id'])
        if model_id is None:
            return jsonify({'error': NO_MODEL}), 400
        data = {**data, 'model_id': model_id}
    if 'system_prompt_id' in data:
        try:
            data = {**data, 'system_prompt_id': checked_prompt_id(current_user, data['system_prompt_id'],
                                                                  current=chat.system_prompt_id)}
        except ValueError as e:
            return jsonify({'error': str(e)}), 400
    if 'custom_system_prompt' in data and not get_effective_setting('allow_custom_prompts', current_user.id, True):
        data = {k: v for k, v in data.items() if k != 'custom_system_prompt'}
    try:
        data = {**data, **_chat_fields(data)}
        if 'hidden' in data:
            chat.hidden = hidden_value(data)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    for key in exercise_copies.COPIED:
        if key in data:
            setattr(chat, key, data[key])
    try:
        apply_greeting_fields(chat, data, current_user)
        apply_cast_fields(chat, data, current_user)
        apply_chat_guide_fields(chat, data, current_user)
        need_help.apply_chat_fields(chat, data)
        final_message.apply_chat_fields(chat, data)
    except ValueError as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400

    # A new final message finishes the conversations that already have it.
    finished = final_message.finish_past(chat) if chat.final_phrase != before['final_phrase'] else 0
    # Copies nobody has started follow the exercise (services/exercise_copies.py),
    # including copies made before 0.9.0 that were left behind.
    followed = exercise_copies.follow(chat) if set(data) & set(exercise_copies.COPIED) else 0
    changes = audit_changes(before, chat)
    if changes or followed:
        _log_provider_action('flow_chat_updated', 'flow_chat', chat.id,
                             {'changes': changes, **({'copies_updated': followed} if followed else {}),
                              **({'conversations_finished': finished} if finished else {})})
    db.session.commit()
    return jsonify(chat.to_dict())


def _optional_text(data, key):
    """data[key] as text, or None when it's null or blank. ValueError when
    it's something else."""
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f'{key} must be text.')
    return value if value.strip() else None


@provider_bp.route("/api/provider/chats/<int:chat_id>/prompt-preview", methods=['POST'])
@role_required('provider')
def preview_chat_prompt(chat_id):
    """What the AI would be told when a conversation with this chat starts:
    the saved settings, with any unsaved values from the request laid over
    them. Nothing is saved. Optional keys: system_prompt_id,
    custom_system_prompt, study_instructions, persona, guide_id,
    guide_to_model, final_phrase. The participant's safety plan isn't
    included; "clinical" says whether one would be. "final_message_found" says
    whether the instructions have the exercise's final message (null: it has
    none)."""
    from types import SimpleNamespace

    from prompts.composer import compose_sections
    from ..models import Guide
    from ..services.prompt_layers import layers_for

    chat = db.get_or_404(FlowChat, chat_id)
    if chat.phase.flow.provider_id != current_user.id:
        abort(404)   # another researcher's: as if it didn't exist

    data = request.json or {}
    try:
        prompt_id = chat.system_prompt_id
        if 'system_prompt_id' in data:
            prompt_id = checked_prompt_id(current_user, data['system_prompt_id'], current=chat.system_prompt_id)
        custom_text = chat.custom_system_prompt
        if 'custom_system_prompt' in data and get_effective_setting('allow_custom_prompts', current_user.id, True):
            custom_text = _optional_text(data, 'custom_system_prompt')
        layers = layers_for(current_user.id, system_prompt=db.session.get(SystemPrompt, prompt_id) if prompt_id else None,
                            custom_text=custom_text)
        if 'study_instructions' in data:
            layers['interaction_context_override'] = _optional_text(data, 'study_instructions')
        if 'persona' in data:
            layers['persona_override'] = _optional_text(data, 'persona')
        # The guide's settings as they'd be saved (same checks), on a copy.
        guide_choice = SimpleNamespace(guide_id=chat.guide_id, guide_opens_on_start=chat.guide_opens_on_start,
                                       guide_to_model=chat.guide_to_model)
        apply_chat_guide_fields(guide_choice, {k: data[k] for k in ('guide_id', 'guide_to_model') if k in data},
                                current_user)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    guide = db.session.get(Guide, guide_choice.guide_id) if guide_choice.guide_id else None
    # As at conversation start: only the participant page that shows guides
    # (v2) gives the model the guide.
    if guide is not None and guide.deleted_at is None and guide_choice.guide_to_model and uses_v2():
        layers['guide'] = (guide.title, guide.body_md)

    sections = compose_sections(**layers)
    phrase = data.get('final_phrase', chat.final_phrase)
    found = (final_message.in_instructions(phrase, sections)
             if isinstance(phrase, str) and phrase.strip() else None)
    return jsonify({'sections': [section.to_dict() for section in sections],
                    'clinical': layers['is_clinical_use'], 'final_message_found': found})


@provider_bp.route("/api/provider/chats/<int:chat_id>", methods=['DELETE'])
@role_required('provider')
def delete_flow_chat(chat_id):
    """Delete a chat from a phase. Participants who have it stop seeing it:
    their copies are hidden (and can't be sent to) before the link to this
    chat is cleared. Their conversations stay, as the study's record; so do
    this chat's settings, in the audit log."""
    chat = db.get_or_404(FlowChat, chat_id)
    if chat.phase.flow.provider_id != current_user.id:
        abort(404)   # another researcher's: as if it didn't exist

    hidden = ChatTemplate.query.filter_by(flow_chat_id=chat.id).update({'visible': False},
                                                                       synchronize_session=False)
    _log_provider_action('flow_chat_deleted', 'flow_chat', chat.id,
                         {'chat': chat.to_dict(), 'templates_hidden': hidden})
    _unlink_templates([chat.id])
    db.session.delete(chat)
    db.session.commit()
    return jsonify({'status': 'success'})


# ── Who a change reaches ──────────────────────────────────────

def _reach_fields():
    """?fields=a,b as a list of field names."""
    return [f for f in (part.strip() for part in request.args.get('fields', '').split(',')) if f]


def _reach_response(report):
    try:
        return jsonify(report())
    except ValueError as e:
        return jsonify({'error': str(e)}), 400


@provider_bp.route("/api/provider/chats/<int:chat_id>/reach", methods=['GET', 'POST'])
@role_required('provider')
def chat_reach(chat_id):
    """Who saving changes to these fields of an exercise reaches, in words
    the save dialog shows (services/reach.py). POST {"final_phrase": ...} to
    count the conversations that already have a new final message."""
    chat = db.get_or_404(FlowChat, chat_id)
    if chat.phase.flow.provider_id != current_user.id:
        abort(404)   # another researcher's: as if it didn't exist
    data = (request.get_json(silent=True) or {}) if request.method == 'POST' else {}
    return _reach_response(lambda: reach.for_chat(chat, _reach_fields(),
                                                  final_message.checked(data.get('final_phrase'))))


@provider_bp.route("/api/provider/phases/<int:phase_id>/reach", methods=['GET'])
@role_required('provider')
def phase_reach(phase_id):
    """Who saving changes to these fields of a group reaches."""
    phase = db.get_or_404(FlowPhase, phase_id)
    if phase.flow.provider_id != current_user.id:
        abort(404)   # another researcher's: as if it didn't exist
    return _reach_response(lambda: reach.for_phase(phase, _reach_fields()))


@provider_bp.route("/api/provider/study/reach", methods=['GET'])
@role_required('provider')
def study_reach():
    """Who saving changes to these study-wide settings reaches."""
    return _reach_response(lambda: reach.for_study(current_user.id, _reach_fields()))


# ── Enrollment ────────────────────────────────────────────────

DAY_SECONDS = 86400


@provider_bp.route("/api/provider/flows/<int:flow_id>/enroll", methods=['POST'])
@role_required('provider')
def enroll_patients(flow_id):
    """Enroll patients in a flow. Generates ChatWindows and ChatTemplates."""
    flow = db.get_or_404(StudyFlow, flow_id)
    if flow.provider_id != current_user.id:
        abort(404)   # another researcher's: as if it didn't exist

    # Always-available flows may be enrolled into before any chats exist — the
    # roster is built first and chats are added later, at which point
    # create_flow_chat backfills them into the enrolled participants' windows.
    # Phased and recurring flows still require chats up front, because their
    # windows are dated off the enrollment moment and generated from the chats
    # that exist at that instant.
    if not can_enroll(flow):
        return jsonify({'error': 'Flow must have at least one phase with chats before enrolling'}), 400

    data = request.json or {}
    patient_ids = data.get('patient_ids', [])
    if not patient_ids:
        return jsonify({'error': 'No patients specified'}), 400

    enrolled = _enroll_in_flow(flow, patient_ids)
    db.session.commit()
    return jsonify({'status': 'success', 'enrolled': len(enrolled)})


def can_enroll(flow):
    """Whether participants can be enrolled in a flow now. Always-available
    flows can be enrolled into before any chats exist (create_flow_chat
    backfills chats added later). Phased and recurring flows need chats up
    front: their windows are dated off the enrollment moment and generated
    from the chats that exist then."""
    return flow.flow_type == 'always' or any(p.chats for p in flow.phases)


def _enroll_in_flow(flow, patient_ids):
    """Enroll the researcher's participants in a flow, generating their
    windows and chats. Participants already active are skipped; withdrawn
    ones are re-enrolled on their old row. Logged; not committed. Returns
    the ids enrolled."""
    flow_id = flow.id
    enrolled = []
    reactivated = []
    for pid in patient_ids:
        if not current_user.can_access_patient(pid):
            continue

        enrollment_time = time.time()
        existing = FlowEnrollment.query.filter_by(flow_id=flow_id, patient_id=pid).first()
        if existing is not None:
            if existing.is_active:
                continue
            # Re-enrolling someone previously withdrawn reuses the row. The
            # unique constraint forbids a second one anyway, and holding the id
            # stable keeps any saved report-v2 'enrollment' scope pointing at
            # real data. The withdrawal itself survives in the audit log.
            existing.status = FlowEnrollment.STATUS_ACTIVE
            existing.withdrawn_at = None
            existing.enrolled_at = enrollment_time
            reactivated.append(pid)
        else:
            db.session.add(FlowEnrollment(
                flow_id=flow_id, patient_id=pid, enrolled_at=enrollment_time,
                status=FlowEnrollment.STATUS_ACTIVE,
            ))

        _generate_windows_for_enrollment(flow, pid, enrollment_time)
        enrolled.append(pid)

    if enrolled:
        _log_provider_action('patients_enrolled', 'study_flow', flow_id,
                             {'patient_ids': enrolled, 'count': len(enrolled),
                              'reactivated': reactivated})
    return enrolled


def _generate_windows_for_enrollment(flow, patient_id, enrollment_time):
    """Generate ChatWindows and ChatTemplates for a patient enrollment."""
    if flow.flow_type == 'always':
        for phase in flow.phases:
            _create_window_from_phase(flow, phase, patient_id,
                                     start=enrollment_time,
                                     end=enrollment_time + (365 * DAY_SECONDS),
                                     phase_label=None)

    elif flow.flow_type == 'phased':
        for phase in flow.phases:
            start = enrollment_time + (phase.start_day * DAY_SECONDS)
            end = enrollment_time + (phase.end_day * DAY_SECONDS) if phase.end_day else start + (365 * DAY_SECONDS)
            _create_window_from_phase(flow, phase, patient_id, start=start, end=end,
                                     phase_label=phase.name)

    elif flow.flow_type == 'recurring':
        cadence = flow.cadence_days or 7
        cycles = flow.cycle_count or 1
        phase = flow.phases[0] if flow.phases else None
        if not phase:
            return
        for cycle in range(cycles):
            start = enrollment_time + (cycle * cadence * DAY_SECONDS)
            end = enrollment_time + ((cycle + 1) * cadence * DAY_SECONDS)
            _create_window_from_phase(flow, phase, patient_id, start=start, end=end,
                                     title_suffix=f" - Cycle {cycle + 1}",
                                     phase_label=f"Cycle {cycle + 1} of {cycles}")


def _create_window_from_phase(flow, phase, patient_id, start, end, title_suffix='', phase_label=None):
    """Create a ChatWindow with ChatTemplates from a FlowPhase."""
    window = ChatWindow(
        patient_id=patient_id,
        provider_id=flow.provider_id,
        title=phase.name + title_suffix,
        start_date=start,
        end_date=end,
        report_config=flow.report_config,
        flow_name=flow.name,
        flow_id=flow.id,
        phase_id=phase.id,
        phase_label=phase_label,
    )
    db.session.add(window)
    db.session.flush()

    for chat in phase.chats:
        exercise_copies.add(window, chat)
    return window




def _unlink_templates(flow_chat_ids):
    """Detach participants' chats from study-design chats about to be deleted.

    Databases migrated with migrate_schema.py have no foreign key on
    flow_chat_id to do this, and a dangling id could later match a new chat.
    """
    if flow_chat_ids:
        ChatTemplate.query.filter(ChatTemplate.flow_chat_id.in_(flow_chat_ids)).update(
            {ChatTemplate.flow_chat_id: None}, synchronize_session=False)


def _backfill_chat_to_enrollments(flow, phase, chat):
    """Push a newly-added chat out to participants already enrolled.

    Only always-available flows backfill. Their windows are open-ended, so a
    chat added later is still reachable by the participant. Phased and
    recurring windows are pinned to dates computed at enrollment and may
    already have closed, so injecting a chat into them would rewrite the
    historical record rather than extend an open one.

    Returns the number of participants whose windows were updated.
    """
    if flow.flow_type != 'always':
        return 0

    enrollments = FlowEnrollment.query.filter(
        FlowEnrollment.flow_id == flow.id,
        FlowEnrollment.active_filter(),
    ).all()

    touched = 0
    for enrollment in enrollments:
        window = ChatWindow.query.filter_by(
            flow_id=flow.id,
            phase_id=phase.id,
            patient_id=enrollment.patient_id,
            visible=True,
        ).first()

        if window is None:
            # Enrolled before this phase existed, so there is no window to
            # extend — generate it now. This also materializes every other
            # chat already on the phase.
            start = enrollment.enrolled_at or time.time()
            _create_window_from_phase(flow, phase, enrollment.patient_id,
                                      start=start,
                                      end=start + (365 * DAY_SECONDS),
                                      phase_label=None)
        else:
            exercise_copies.add(window, chat)
        touched += 1

    return touched


@provider_bp.route("/api/provider/flows/<int:flow_id>/enroll/<int:patient_id>", methods=['DELETE'])
@role_required('provider')
def unenroll_patient(flow_id, patient_id):
    """Withdraw a participant from a flow.

    Withdrawal is a soft delete. The enrollment row, every conversation, every
    finished window and every report generated from them are left untouched —
    the participant's history is the research record. Only windows that haven't
    finished yet are hidden, which is enough to remove them from the
    participant's view and to make send_message reject further messages.
    """
    flow = db.get_or_404(StudyFlow, flow_id)
    if flow.provider_id != current_user.id:
        abort(404)   # another researcher's: as if it didn't exist
    if not current_user.can_access_patient(patient_id):
        abort(403)

    hidden = _withdraw_from_flow(flow, patient_id)
    if hidden is None:
        return jsonify({'error': 'Participant is not enrolled in this flow'}), 404
    db.session.commit()
    return jsonify({'status': 'success', 'windows_hidden': hidden})


def _withdraw_from_flow(flow, patient_id):
    """Withdraw an active participant from a flow (see unenroll_patient).
    Logged; not committed. Returns the windows hidden, or None when they
    weren't enrolled."""
    enrollment = FlowEnrollment.query.filter_by(flow_id=flow.id, patient_id=patient_id).first()
    if enrollment is None or not enrollment.is_active:
        return None
    now = time.time()
    enrollment.status = FlowEnrollment.STATUS_WITHDRAWN
    enrollment.withdrawn_at = now
    hidden = _hide_unfinished_windows(flow, patient_id, now)
    _log_provider_action('patient_unenrolled', 'study_flow', flow.id,
                         {'patient_id': patient_id, 'enrollment_id': enrollment.id, 'windows_hidden': hidden})
    return hidden


def _hide_unfinished_windows(flow, patient_id, now):
    """Hide a participant's not-yet-finished windows for one flow.

    Windows whose end_date has already passed are left alone — they and their
    reports are the historical record. Nothing is ever deleted here.

    Legacy windows generated before the flow_id FK existed are matched on
    flow_name instead, mirroring the fallback the report-v2 scope resolver uses.
    """
    windows = ChatWindow.query.filter(
        ChatWindow.patient_id == patient_id,
        ChatWindow.visible.is_(True),
        ChatWindow.end_date >= now,
        or_(ChatWindow.flow_id == flow.id,
            and_(ChatWindow.flow_id.is_(None),
                 ChatWindow.flow_name == flow.name)),
    ).all()

    for window in windows:
        window.visible = False
    return len(windows)


@provider_bp.route("/api/provider/flows/<int:flow_id>/enrollments", methods=['GET'])
@role_required('provider')
def get_enrollments(flow_id):
    """Get all enrollments for a flow with progress info."""
    flow = db.get_or_404(StudyFlow, flow_id)
    if flow.provider_id != current_user.id:
        abort(404)   # another researcher's: as if it didn't exist

    enrollments = FlowEnrollment.query.filter_by(flow_id=flow_id).all()
    result = []
    for e in enrollments:
        # Count total and completed chats for this patient in this flow's windows
        windows = ChatWindow.query.filter_by(
            patient_id=e.patient_id, provider_id=flow.provider_id
        ).all()
        total_chats = 0
        completed_chats = 0
        current_phase = None
        now = time.time()
        for w in windows:
            templates = w.templates.all()
            total_chats += len(templates)
            for t in templates:
                conv = Conversation.query.filter_by(
                    user_id=e.patient_id, window_id=w.id, template_id=t.id
                ).first()
                if conv and conv.messages.count() > 0:
                    completed_chats += 1
            status = w.compute_status(now)
            if status == 'active':
                current_phase = w.title

        result.append({
            **e.to_dict(),
            'total_chats': total_chats,
            'completed_chats': completed_chats,
            'current_phase': current_phase,
        })

    return jsonify(result)
