import json
import time
from flask import Blueprint, jsonify, request, abort
from flask_login import login_required, current_user
from sqlalchemy import or_
from ..extensions import db
from ..models import ChatWindow, ChatTemplate, User, Conversation, SafetyPlan, ProviderFeatureFlags
from ..utils.settings_resolution import get_effective_setting
from ..utils.prompt_access import checked_prompt_id
from ..services import exercise_versions, participant_nav, readiness, test_participants
from ..services.guides import note_stored_from

window_bp = Blueprint("chat_windows", __name__, url_prefix="/api/windows")

@window_bp.route("/", methods=["GET"])
@login_required
def get_chat_windows():
    """Get chat windows for current user or managed patients"""
    if current_user.is_patient():
        # A test participant has the whole study as it's saved now.
        if current_user.is_test_participant and test_participants.sync(current_user):
            db.session.commit()
        # Get visible windows for current patient
        windows = ChatWindow.query.filter_by(patient_id=current_user.id, visible=True).all()
    elif current_user.is_provider():
        # Get windows for all patients managed by provider
        patient_id = request.args.get('patient_id')
        if patient_id:
            # Check if provider manages this patient
            if not current_user.can_access_patient(int(patient_id)):
                abort(403)
            windows = ChatWindow.query.filter_by(patient_id=patient_id).all()
        else:
            windows = ChatWindow.query.filter_by(provider_id=current_user.id).all()
    else:
        abort(403)

    # Include templates for each window
    result = []
    for window in windows:
        window_data = window.to_dict()
        templates = window.templates.filter_by(visible=True).order_by(ChatTemplate.order_index).all()
        if current_user.is_patient():
            # An exercise that isn't ready, or that the research team has
            # hidden, is hidden until it's started (services/readiness.py).
            started = {c.template_id for c in Conversation.query.filter_by(user_id=current_user.id,
                                                                           window_id=window.id)}
            templates = [t for t in templates
                         if t.id in started or not readiness.hidden_from(current_user, t, window.provider_id)]
            # A hidden group with nothing started isn't there at all.
            if (not templates and not current_user.is_test_participant
                    and readiness.group_hidden(window)):
                continue
        window_data['templates'] = [t.to_dict() for t in templates]

        # Add patient name for provider view
        if current_user.is_provider() or current_user.is_admin():
            patient = db.session.get(User, window.patient_id)
            window_data['patient_name'] = patient.username if patient else 'Unknown'

        # Check if conversations exist for each template
        for template in window_data['templates']:
            existing_conv = Conversation.query.filter_by(
                user_id=window.patient_id,
                window_id=window.id,
                template_id=template['id']
            ).first()
            template['has_conversation'] = existing_conv is not None
            template['conversation_id'] = existing_conv.id if existing_conv else None

        result.append(window_data)

    return jsonify(result)


@window_bp.route("/<int:window_id>", methods=["GET"])
@login_required
def get_chat_window(window_id):
    """Get detailed data for a specific window (for editing)"""
    if not current_user.is_provider():
        abort(403)

    window = db.get_or_404(ChatWindow, window_id)

    # Check if provider owns this window
    if window.provider_id != current_user.id:
        abort(403)

    # The templates the edit form shows; hidden ones aren't part of the edit
    templates = (ChatTemplate.query.filter_by(window_id=window_id, visible=True)
                 .order_by(ChatTemplate.order_index, ChatTemplate.id).all())

    window_data = window.to_dict()
    window_data['templates'] = [
        {
            'id': t.id,
            'title': t.title,
            'purpose': t.purpose,
            'model_id': t.model_id,
            'system_prompt_id': t.system_prompt_id,
            'custom_system_prompt': t.custom_system_prompt,
            'max_messages': t.max_messages,
            'order_index': t.order_index
        }
        for t in templates
    ]
    window_data['report_config'] = window.get_report_config()

    return jsonify(window_data)


@window_bp.route("/current", methods=["GET"])
@login_required
def get_current_windows():
    """The participant's open chat windows, with their templates. What counts
    as visible is decided in services/participant_nav.py."""
    if not current_user.is_patient():
        abort(403)

    result = []
    for group in participant_nav.build(current_user).open_groups:
        window_data = group.window.to_dict()
        window_data['templates'] = []
        for exercise in group.exercises:
            template = exercise.template.to_dict()
            template['has_conversation'] = exercise.conversation is not None
            template['conversation_id'] = exercise.conversation_id
            window_data['templates'].append(template)
        result.append(window_data)

    return jsonify(result)

@window_bp.route("/", methods=["POST"])
@login_required
def create_chat_window():
    """Create a new chat window (provider only)"""
    if not current_user.is_provider():
        abort(403)

    data = request.json or {}

    # Validate patient access
    patient_id = data.get('patient_id')
    if not current_user.can_access_patient(patient_id):
        abort(403)

    # Create window
    window = ChatWindow(
        patient_id=patient_id,
        provider_id=current_user.id,
        title=data.get('title'),
        description=data.get('description'),
        start_date=data.get('start_date'),
        end_date=data.get('end_date')
    )
    db.session.add(window)
    db.session.flush()  # Get the ID without committing
    window.status = window.compute_status()

    # Handle report configuration
    report_config = data.get('report_config')
    if report_config:
        window.set_report_config(report_config)
        print(f"Report config for window {window.id}: {report_config}")

    # Create templates
    can_set_custom_prompts = get_effective_setting('allow_custom_prompts', current_user.id, True)

    # Admin-enforced model allowlist for this provider
    flags = ProviderFeatureFlags.query.filter_by(provider_id=current_user.id).first()
    admin_allowed_models = json.loads(flags.allowed_models) if flags and flags.allowed_models else None

    templates = data.get('templates', [])
    for idx, template_data in enumerate(templates):
        custom_prompt = template_data.get('custom_system_prompt')
        if not can_set_custom_prompts:
            custom_prompt = None

        # Validate model against admin allowlist
        tmpl_model_id = template_data.get('model_id')
        if admin_allowed_models and tmpl_model_id not in admin_allowed_models:
            return jsonify({'error': f'Model {tmpl_model_id} is not permitted for this study'}), 403

        # Only a prompt this researcher may use; else their default.
        try:
            prompt_id = checked_prompt_id(current_user, template_data.get('system_prompt_id'))
        except ValueError as e:
            db.session.rollback()
            return jsonify({'error': str(e)}), 400
        if not prompt_id and flags and flags.default_system_prompt_id:
            prompt_id = flags.default_system_prompt_id

        template = ChatTemplate(
            window_id=window.id,
            title=template_data.get('title'),
            purpose=template_data.get('purpose'),
            model_id=tmpl_model_id,
            system_prompt_id=prompt_id,
            custom_system_prompt=custom_prompt,
            max_messages=template_data.get('max_messages'),
            order_index=idx
        )
        db.session.add(template)

    window.status = window.compute_status()
    db.session.commit()
    return jsonify(window.to_dict())

@window_bp.route("/<int:window_id>", methods=["PUT"])
@login_required
def update_chat_window(window_id):
    """Update a chat window (provider only)"""
    if not current_user.is_provider():
        abort(403)

    window = db.get_or_404(ChatWindow, window_id)

    # Check if provider owns this window
    if window.provider_id != current_user.id:
        abort(403)

    data = request.json or {}

    # Check the templates before changing anything
    if 'templates' in data:
        flags = ProviderFeatureFlags.query.filter_by(provider_id=current_user.id).first()
        admin_allowed_models = json.loads(flags.allowed_models) if flags and flags.allowed_models else None
        for template_data in data['templates']:
            tmpl_model_id = template_data.get('model_id')
            if admin_allowed_models and tmpl_model_id not in admin_allowed_models:
                return jsonify({'error': f'Model {tmpl_model_id} is not permitted for this study'}), 403

        current = {t.id: t for t in ChatTemplate.query.filter_by(window_id=window_id, visible=True)}
        sent_ids = [t.get('id') for t in data['templates'] if t.get('id') is not None]
        if len(set(sent_ids)) != len(sent_ids) or not set(sent_ids) <= set(current):
            return jsonify({'error': 'Templates must be this window\'s, each listed once'}), 400

    # Update window fields
    if 'title' in data:
        window.title = data['title']
    if 'description' in data:
        window.description = data['description']
    if 'start_date' in data:
        window.start_date = data['start_date']
    if 'end_date' in data:
        window.end_date = data['end_date']
    if 'visible' in data:
        window.visible = data['visible']
    elif 'is_active' in data:
        window.visible = data['is_active']

    window.updated_at = time.time()

    # The templates sent are the window's visible templates, in order. Ones
    # with an id are updated in place: participants' conversations point at
    # them (conversations.template_id), so they keep their ids.
    if 'templates' in data:
        can_set_custom_prompts = get_effective_setting('allow_custom_prompts', current_user.id, True)
        sent = set(sent_ids)

        for template_id, template in current.items():
            if template_id in sent:
                continue
            if Conversation.query.filter_by(template_id=template_id).first():
                template.visible = False  # started: keep it for its conversations
            else:
                db.session.delete(template)

        # Fields left out of a template keep their values (the form doesn't
        # send max_messages, for one)
        for idx, template_data in enumerate(data['templates']):
            template = current.get(template_data.get('id'))
            is_new = template is None
            if is_new:
                template = ChatTemplate(window_id=window_id)
                db.session.add(template)
            template.order_index = idx
            for field in ('title', 'purpose', 'model_id', 'max_messages'):
                if field in template_data or is_new:
                    setattr(template, field, template_data.get(field))
            if 'custom_system_prompt' in template_data and can_set_custom_prompts:
                template.custom_system_prompt = template_data['custom_system_prompt']

            # Only a prompt this researcher may use (an unchanged one stays);
            # else their default.
            if 'system_prompt_id' in template_data or is_new:
                try:
                    prompt_id = checked_prompt_id(current_user, template_data.get('system_prompt_id'),
                                                  current=None if is_new else template.system_prompt_id)
                except ValueError as e:
                    db.session.rollback()
                    return jsonify({'error': str(e)}), 400
                if not prompt_id and flags and flags.default_system_prompt_id:
                    prompt_id = flags.default_system_prompt_id
                template.system_prompt_id = prompt_id

    # Handle report configuration
    report_config = data.get('report_config')
    if report_config:
        window.set_report_config(report_config)
        print(f"Updated report config for window {window.id}: {report_config}")

    db.session.commit()
    return jsonify(window.to_dict())

@window_bp.route("/<int:window_id>", methods=["DELETE"])
@login_required
def delete_chat_window(window_id):
    """Delete a chat window (provider only)"""
    if not current_user.is_provider():
        abort(403)

    window = db.get_or_404(ChatWindow, window_id)

    # Check if provider owns this window
    if window.provider_id != current_user.id:
        abort(403)

    # Check if there are any conversations in this window
    if window.conversations.count() > 0:
        # Instead of deleting, just deactivate it
        window.visible = False
        db.session.commit()
        return jsonify({'message': 'Window deactivated (has existing conversations)'})

    # If no conversations, safe to delete
    db.session.delete(window)
    db.session.commit()
    return jsonify({'message': 'Window deleted'})

@window_bp.route("/<int:window_id>/templates", methods=["POST"])
@login_required
def add_template_to_window(window_id):
    """Add a single template to an existing window (provider only)."""
    if not current_user.is_provider():
        abort(403)

    window = db.get_or_404(ChatWindow, window_id)
    if window.provider_id != current_user.id:
        abort(403)

    data = request.json or {}
    max_order = max([t.order_index for t in window.templates.all()], default=-1)
    try:
        prompt_id = checked_prompt_id(current_user, data.get('system_prompt_id'))
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    can_set_custom_prompts = get_effective_setting('allow_custom_prompts', current_user.id, True)

    template = ChatTemplate(
        window_id=window_id,
        title=data.get('title', 'New Chat'),
        purpose=data.get('purpose'),
        model_id=data['model_id'],
        system_prompt_id=prompt_id,
        custom_system_prompt=data.get('custom_system_prompt') if can_set_custom_prompts else None,
        max_messages=data.get('max_messages'),
        order_index=max_order + 1,
    )
    db.session.add(template)
    db.session.commit()
    return jsonify(template.to_dict()), 201


@window_bp.route("/start_conversation", methods=["POST"])
@login_required
def start_conversation_from_template():
    """Start a conversation from a chat template"""
    if not current_user.is_patient():
        abort(403)

    data = request.json or {}
    template_id = data.get('template_id')

    template = db.get_or_404(ChatTemplate, template_id)
    window = template.window

    # Check if window is for current patient and is active
    if window.patient_id != current_user.id or not window.is_current():
        abort(403)
    # Hidden templates and windows (withdrawn participants' windows among them)
    # don't exist for the participant (services/participant_nav.py).
    if not template.visible or not window.visible:
        abort(404)
    # Nor does an exercise that isn't ready or is hidden, until it's started (services/readiness.py).
    if (readiness.hidden_from(current_user, template, window.provider_id)
            and not Conversation.query.filter_by(user_id=current_user.id, window_id=window.id,
                                                 template_id=template.id).first()):
        abort(404)

    # Safety plan gating: patient must have an active (approved) safety plan.
    # Test participants aren't held up by it (services/test_participants.py).
    if (get_effective_setting('require_safety_plan', window.provider_id, True)
            and not current_user.is_test_participant):
        active_plan = SafetyPlan.get_active_plan(current_user.id)
        if not active_plan:
            return jsonify({
                'error': 'You must have an approved safety plan before starting conversations. '
                         'Please complete your safety plan sections first.'
            }), 403

    # Check if conversation already exists for this template (one started
    # over doesn't count: a new one followed it)
    existing = Conversation.query.filter(
        Conversation.user_id == current_user.id,
        Conversation.window_id == window.id,
        Conversation.template_id == template_id,
        or_(Conversation.end_reason.is_(None), Conversation.end_reason != Conversation.RESTARTED),
    ).order_by(Conversation.id).first()

    if existing:
        return jsonify({'conversation_id': existing.id, 'existing': True})

    # Create new conversation, with the exercise version it starts with
    # (services/exercise_versions.py).
    from prompts.composer import SEPARATOR
    sections = template.get_system_prompt_sections()
    conversation = Conversation(
        user_id=current_user.id,
        title=template.title,
        model_id=template.model_id,
        system_prompt_id=template.system_prompt_id,
        system_prompt_content=SEPARATOR.join(section.text for section in sections),
        window_id=window.id,
        template_id=template_id,
        version_id=exercise_versions.at_start(template, current_user, sections, window.provider_id).id,
    )
    db.session.add(conversation)
    db.session.flush()
    note_stored_from(conversation)
    db.session.commit()

    return jsonify({'id': conversation.id, 'conversation_id': conversation.id, 'existing': False})
