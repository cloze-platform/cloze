import json
import re
import time
from datetime import datetime
from flask import Blueprint, render_template, jsonify, request, abort, redirect, current_app, url_for
from flask_login import login_required, current_user
from sqlalchemy.exc import IntegrityError
from ..extensions import db
from ..models import (
    User, ProviderPatient, ProviderSettings, SystemPrompt,
    Conversation, Model, Message, SavedSelection, ChatWindow, ChatTemplate
)
from ..services import exercise_versions, final_message, generation
from ..models import ProviderFeatureFlags
from ..utils.settings_resolution import Settings, get_effective_setting, get_provider_id_for_patient
from ..services.greeting import resolve_greeting
from ..services.speakers import cast_for_template, reply_parts
from ..services.guides import note_stored_from, with_guide
from ..services import participant_nav, readiness, study_features, test_participants
from ..services.safety import checks as safety_checks, settings as safety_settings, view as safety_view
from ..services.conversation_end import end as end_conversation, restart, stamp_window_closed, turn_limit
from ..utils.participant_ui import uses_v2
from ..utils.decorators import role_required
from ..utils.prompt_access import prompts_for_provider
from .participant import render_home as render_participant_home

conv_bp = Blueprint("conversations", __name__, url_prefix="")

# -------- User dashboards / pages

@conv_bp.route("/dashboard")
@login_required
def user_dashboard():
    if current_user.is_admin():
        return render_template("admin_dashboard.html")
    elif current_user.is_provider():
        return render_template("provider_dashboard.html")
    # Participants: the redesigned pages when the instance has switched to them.
    # A link into today's page (/dashboard?conversation=<id>) opens the exercise.
    if uses_v2():
        conversation_id = request.args.get('conversation', '')
        if re.fullmatch(r'[0-9]{1,12}', conversation_id):
            return redirect(url_for('participant.exercise', conversation_id=int(conversation_id)))
        return render_participant_home()
    return render_template("user_dashboard.html")

@conv_bp.route("/chat-windows")
@login_required
def new_conversation():
    if current_user.is_patient():
        return redirect('/dashboard')
    return render_template("user_chat_windows.html")

@conv_bp.route("/my-reports")
@login_required
def patient_reports():
    if current_user.is_patient():
        return redirect('/reports' if uses_v2() else '/dashboard')
    return render_template("patient_reports.html")

@conv_bp.route("/api/provider_settings")
@login_required
def get_provider_settings_for_current_user():
    """Provider settings as applied to current patient"""
    if not current_user.is_patient():
        return jsonify(None)

    provider_assignment = ProviderPatient.query.filter_by(patient_id=current_user.id).first()
    if not provider_assignment:
        return jsonify(None)

    settings = (ProviderSettings.query.filter_by(
        provider_id=provider_assignment.provider_id,
        patient_id=current_user.id
    ).first() or ProviderSettings.query.filter_by(
        provider_id=provider_assignment.provider_id,
        patient_id=None
    ).first())

    if not settings:
        return jsonify(None)

    return jsonify({
        'allowed_models': json.loads(settings.allowed_models or '[]'),
        'system_prompt_id': settings.system_prompt_id,
        'time_window_start': settings.time_window_start,
        'time_window_end': settings.time_window_end,
        'max_messages_per_day': settings.max_messages_per_day,
    })

@conv_bp.route("/api/access-window")
@login_required
def get_access_window():
    """Current participant's access-hours status — drives the 'snoozing' takeover."""
    if not current_user.is_patient():
        return jsonify({'enabled': False})
    return jsonify(participant_nav.opening_hours(get_provider_id_for_patient(current_user.id)))


@conv_bp.route("/conversation/<int:conversation_id>")
@login_required
def view_conversation(conversation_id):
    conversation = db.get_or_404(Conversation, conversation_id)
    if not current_user.can_access_patient(conversation.user_id):
        abort(403)

    # Patients use the unified dashboard, or on v2 the exercise page
    if current_user.is_patient():
        if uses_v2():
            return redirect(url_for('participant.exercise', conversation_id=conversation_id))
        return redirect('/dashboard?conversation=' + str(conversation_id))

    can_send_messages = False
    is_provider = current_user.is_provider()
    window_status = None
    has_report = False
    window_id = None

    # Check if conversation belongs to an expired window
    if conversation.window_id:
        window = db.session.get(ChatWindow, conversation.window_id)
        if window:
            window_status = window.compute_status()
            window_id = window.id
            from ..models import Report
            has_report = Report.query.filter_by(window_id=window.id).first() is not None

    return render_template("conversation.html", conversation_id=conversation_id, can_send_messages=can_send_messages, is_provider=is_provider, window_status=window_status, patient_id=conversation.user_id, has_report=has_report, window_id=window_id)

@conv_bp.route("/api/conversation/<int:conversation_id>")
@login_required
def get_conversation_data(conversation_id):
    conversation = db.get_or_404(Conversation, conversation_id)
    if not current_user.can_access_patient(conversation.user_id):
        abort(403)

    messages = conversation.messages.order_by(Message.timestamp).all()

    # Get window info if conversation belongs to a window
    window_end_date = None
    window_id = None
    window_status = None
    if conversation.window_id:
        window = db.session.get(ChatWindow, conversation.window_id)
        if window:
            window_end_date = window.end_date
            window_id = window.id
            window_status = window.compute_status()
            if stamp_window_closed(conversation, window):
                db.session.commit()

    # Turn limit info
    turn_info = {}
    if current_user.is_patient():
        provider_id = get_provider_id_for_patient(conversation.user_id)
        template = db.session.get(ChatTemplate, conversation.template_id) if conversation.template_id else None
        mt = turn_limit(template, provider_id)
        if mt:
            used = sum(1 for m in messages if m.role == 'user')
            turn_info = {
                'max_turns': mt,
                'turns_used': used,
                'turns_remaining': max(0, mt - used),
                'turn_limit_reached': used >= mt or conversation.end_reason == Conversation.TURN_LIMIT,
            }

    return jsonify({
        'id': conversation.id,
        'title': conversation.title or 'New Conversation',
        'model': {
            'id': conversation.model.id,
            'name': conversation.model.name
        },
        'system_prompt': None if not conversation.system_prompt_id else {
            'id': conversation.system_prompt_id,
            'name': db.session.get(SystemPrompt, conversation.system_prompt_id).name if conversation.system_prompt_id else None
        },
        'window_end_date': window_end_date,
        'window_status': window_status,
        'window_id': window_id,
        'consent_provided': conversation.consent_provided,
        'ended_at': conversation.ended_at,
        'end_reason': conversation.end_reason,
        'messages': [m.to_dict() for m in messages],
        'greeting': resolve_greeting(conversation),
        **turn_info,
        # Safety checks: researchers and admins only, never the participant.
        **({} if current_user.is_patient() else {'safety_checks': safety_view.for_conversation(conversation.id)}),
    })

@conv_bp.route("/api/conversation/<int:conversation_id>/title", methods=["PUT"])
@login_required
def update_conversation_title(conversation_id):
    conversation = db.get_or_404(Conversation, conversation_id)
    if conversation.user_id != current_user.id:
        abort(403)
    data = request.json or {}
    conversation.title = data.get('title', '').strip()[:200]
    conversation.updated_at = time.time()
    db.session.commit()
    return jsonify({'status': 'success', 'title': conversation.title})

@conv_bp.route("/api/conversation/<int:conversation_id>/consent", methods=["POST"])
@login_required
def mark_consent_provided(conversation_id):
    conversation = db.get_or_404(Conversation, conversation_id)
    if conversation.user_id != current_user.id:
        abort(403)
    conversation.consent_provided = True
    db.session.commit()
    return jsonify({'status': 'success', 'consent_provided': True})

@conv_bp.route("/api/conversations")
@login_required
def get_conversations():
    """The user's conversations, newest first, then a placeholder for each
    template not started yet in an open or upcoming window. What counts as
    visible is decided in services/participant_nav.py."""
    nav = participant_nav.build(current_user)
    payload = []

    # Every listed conversation's messages in one query.
    messages_by_conversation = {chat.conversation.id: [] for chat in nav.chats}
    if messages_by_conversation:
        for m in (Message.query.filter(Message.conversation_id.in_(messages_by_conversation))
                  .order_by(Message.timestamp, Message.id)):
            messages_by_conversation[m.conversation_id].append(m)

    for chat in nav.chats:
        c, window, status = chat.conversation, chat.window, chat.status
        msgs = messages_by_conversation[c.id]
        payload.append({
            'id': c.id,
            'title': c.title or 'Untitled Conversation',
            'model': c.model.name,
            'created_at': c.created_at,
            'updated_at': c.updated_at,
            'message_count': len(msgs),
            'messages': [m.to_dict() for m in msgs],
            'visible': c.visible,
            'is_active': status == 'active' if window else c.visible,
            'is_upcoming': status == 'scheduled' if window else False,
            'window_id': c.window_id,
            'window_status': status,
            'window_end_date': window.end_date if window else None,
            'window_start_date': window.start_date if window else None,
            'window_title': window.title if window else None,
            'window_description': window.description if window else None,
            'template_id': c.template_id
        })

    for group in nav.groups:
        if not (group.is_open or group.is_upcoming):
            continue
        window = group.window
        for exercise in group.exercises:
            if exercise.conversation is not None:
                continue
            template = exercise.template
            title_suffix = " (Not Started)" if group.is_open else " (Scheduled)"
            payload.append({
                'id': None,
                'title': f"{template.title}{title_suffix}",
                'model': template.model.name if template.model else 'Unknown',
                'created_at': window.created_at,
                'updated_at': window.created_at,
                'message_count': 0,
                'messages': [],
                'visible': True,
                'is_active': group.is_open,
                'is_upcoming': group.is_upcoming,
                'window_status': group.status,
                'window_start_date': window.start_date,
                'window_end_date': window.end_date,
                'window_title': window.title,
                'window_description': window.description,
                'template_id': template.id,
                'is_placeholder': True,
                'window_id': window.id
            })

    return jsonify(payload)


@conv_bp.route("/api/conversation/<int:conversation_id>/message", methods=["POST"])
@login_required
def send_message(conversation_id):
    """Send a message and get the model's reply.

    The new participant page names each message (client_message_id). For it:
    the message is saved before the model is called, so a failed reply never
    loses what the participant wrote; a retry with the same id completes that
    message (or returns its saved reply) instead of sending it again; and a
    reply the provider blocks gets a fixed reply pointing to crisis help.
    Today's page sends no id and keeps today's behavior, where a failure
    comes back as a friendly reply.
    """
    conversation = db.get_or_404(Conversation, conversation_id)

    # Only the conversation's own user sends in it. Researchers and admins can
    # read a participant's conversation, but a message they sent would be saved
    # as the participant's words.
    if conversation.user_id != current_user.id:
        abort(403)

    # Participant chats must come from a chat window: only that path stores the
    # composed system prompt, so a windowless conversation would reach the model
    # without the universal safety layers.
    if current_user.is_patient() and not conversation.window_id:
        return jsonify({'error': 'This conversation is not part of a study chat window'}), 403

    data = request.json or {}
    message_text = data.get('message')
    if not isinstance(message_text, str) or not message_text.strip():
        return jsonify({'error': 'Write a message first.'}), 400
    if len(message_text) > MESSAGE_LIMIT:
        return jsonify({'error': f'Messages can be up to {MESSAGE_LIMIT:,} characters.'}), 400

    client_id = data.get('client_message_id')
    pending = None      # this message, saved by an earlier try whose reply failed
    if client_id is not None:
        if not isinstance(client_id, str) or not CLIENT_MESSAGE_ID.fullmatch(client_id):
            return jsonify({'error': 'client_message_id must be 8 to 64 letters, digits or dashes'}), 400
        saved = Message.query.filter_by(conversation_id=conversation.id, client_message_id=client_id).first()
        if saved is not None:
            if saved.content != message_text:
                # New text under a used id (only a hand-made client does this):
                # refuse it, but still scan it.
                if current_user.is_patient():
                    _guard_scan(conversation, message_text, None)
                return jsonify({'error': 'That message id belongs to a different message.'}), 409
            reply = _reply_to(saved)
            if reply is not None:
                return _send_result(conversation, saved, reply, repeat=True)
            pending = saved

    patient = current_user.is_patient()
    provider_id = get_provider_id_for_patient(conversation.user_id) if patient else None
    settings = Settings(provider_id) if patient else None
    # Safety checks (services/safety): 'record', 'alert', or None when off.
    safety_mode = safety_settings.mode_for(settings) if patient else None

    # CLOZE-Guard v0, before any refusal below: a concerning message raises its
    # alert even if the conversation has ended or chat is closed. (A retry of a
    # saved message was scanned on its first try.)
    if patient and pending is None:
        _guard_scan(conversation, message_text, client_id)

    # An ended conversation stays ended (services/conversation_end.py).
    window = db.session.get(ChatWindow, conversation.window_id) if conversation.window_id else None
    if stamp_window_closed(conversation, window):
        db.session.commit()
    if conversation.ended_at is not None:
        return _ended_response(conversation)

    # Check if conversation belongs to a window that isn't open
    if window:
        status = window.compute_status()
        if not window.visible or status != 'active':
            return jsonify({'error': 'Chat window has expired or is no longer active'}), 403
    # Nor an exercise the study team has removed (a hidden template).
    template = db.session.get(ChatTemplate, conversation.template_id) if conversation.template_id else None
    if template is not None and not template.visible:
        return jsonify({'error': 'The study team has removed this exercise.'}), 403
    # Nor a model an admin has switched off (Model.visible): it stops at the
    # next message, in conversations under way too, not only for new ones
    # (services/readiness.py hides exercises not started).
    if conversation.model is None or not conversation.model.visible:
        return jsonify({'error': "This exercise's AI is switched off for now. Your study team can tell you more.",
                        'model_off': True}), 403

    # Max turns per conversation enforcement. A saved message being completed
    # already counts.
    max_turns = None
    turns_used = 0
    if patient:
        # The exercise's own length, else the account's limit.
        max_turns = turn_limit(template, None, settings.get('max_turns_per_conversation'))
        if max_turns:
            turns_used = Message.query.filter_by(conversation_id=conversation_id, role='user').count()
            if pending is not None:
                turns_used -= 1
            if turns_used >= max_turns:
                return jsonify({
                    'error': f'This conversation has reached its maximum of {max_turns} exchanges.',
                    'turn_limit_reached': True,
                    'max_turns': max_turns,
                }), 403

    # Opening hours (CLOZE-Guard v0), the same rule the participant pages use.
    if patient:
        hours = participant_nav.opening_hours(provider_id, settings)
        if hours['enabled'] and not hours['open']:
            return jsonify({
                'error': f"Chat is closed right now. Opening hours: {hours['schedule']}.",
                'outside_access_hours': True,
            }), 403

    # Time window and limits for patients (a saved message being completed was
    # already let through)
    if patient and pending is None:
        provider_assignment = ProviderPatient.query.filter_by(patient_id=current_user.id).first()
        if provider_assignment:
            settings = ProviderSettings.query.filter_by(
                provider_id=provider_assignment.provider_id,
                patient_id=current_user.id
            ).first()
            if settings:
                # Time window check
                if settings.time_window_start and settings.time_window_end:
                    now = datetime.now().strftime('%H:%M')
                    if not (settings.time_window_start <= now <= settings.time_window_end):
                        return jsonify({'error': 'Outside allowed chat hours'}), 403
                # Daily message limit
                if settings.max_messages_per_day:
                    today_start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
                    today_messages = Message.query.join(Conversation).filter(
                        Conversation.user_id == current_user.id,
                        Message.timestamp >= today_start,
                        Message.role == 'user'
                    ).count()
                    if today_messages >= settings.max_messages_per_day:
                        return jsonify({'error': 'Daily message limit reached'}), 403

    # The model sees the whole conversation, then this message. Past the
    # model's context limit, services/generation leaves out the oldest and
    # records which were sent.
    earlier = conversation.messages.order_by(None).order_by(Message.timestamp, Message.id)
    if pending is not None:
        earlier = earlier.filter(Message.id != pending.id)
    earlier_ids = [m.id for m in earlier.with_entities(Message.id)]

    system_prompt = conversation.system_prompt_content
    # A chat's guide goes into the prompt a conversation starts with
    # (ChatTemplate.get_system_prompt_sections). Conversations started before
    # that get it here, after the stored prompt, until they end
    # (services/guides.py). Only on the participant page that shows guides
    # (v2): the model is told the participant can read it.
    if conversation.template_id and uses_v2():
        system_prompt = with_guide(system_prompt, db.session.get(ChatTemplate, conversation.template_id),
                                   conversation.user, conversation)

    # Near the limit, the model is told how many turns are left. The notice
    # is sent after the history, not added to the instructions, so the start
    # of the request stays the same and the provider's cache keeps working.
    # An exercise with a final message ends the way its instructions say, not
    # the way the notice does.
    turns_remaining = None
    turn_notice = None
    final_phrases = final_message.phrases_for(conversation, template)
    if max_turns:
        turns_remaining = max_turns - (turns_used + 1)  # +1 for the message being sent now
        if turns_remaining <= 5:
            turn_notice = (
                f"## Turn Limit Notice\n"
                f"This conversation has {turns_remaining} exchange{'s' if turns_remaining != 1 else ''} remaining "
                f"(out of {max_turns} total). "
            )
            if final_phrases:
                turn_notice += (
                    "This is the last reply in this conversation. End it the way your instructions say. "
                    "If the exercise isn't complete, don't say that it is."
                    if turns_remaining <= 0 else
                    "Keep following your instructions, including how they say to end the conversation."
                )
            elif turns_remaining <= 1:
                turn_notice += (
                    "This is the FINAL exchange. Wrap up the conversation naturally. "
                    "Let the person know you've enjoyed the conversation and that this is "
                    "the last exchange in this session."
                )
            elif turns_remaining <= 3:
                turn_notice += (
                    "The conversation is nearing its end. Begin naturally winding down. "
                    "If there are key takeaways or action items, gently surface them."
                )
            else:
                turn_notice += "Continue the conversation naturally but be aware of the remaining time."

    # Save the participant's message. For the new page it's committed before
    # the model is called, so it's kept whatever happens to the reply.
    if pending is None:
        # The exercise version the page showed, if it says and it's this
        # exercise's (services/exercise_versions.py).
        user_message = Message(conversation_id=conversation_id, role='user', content=message_text,
                               timestamp=time.time(), client_message_id=client_id,
                               version_id=exercise_versions.checked(data.get('version_id'), template, conversation))
        db.session.add(user_message)
        try:
            db.session.flush()
            # Its safety check is written with it, so it can't be lost, and
            # (on the new page) committed before the model is called, so it
            # runs while the reply is written.
            if safety_mode:
                safety_checks.enqueue_message_check(conversation, user_message, provider_id, safety_mode)
            if client_id is not None:
                db.session.commit()
        except IntegrityError:
            # The same message sent twice at once: the other request has it.
            db.session.rollback()
            return jsonify({'error': 'This message is already being sent.', 'in_progress': True,
                            'retry': True}), 409
    else:
        user_message = pending

    # Every attempt is recorded (services/generation): what was sent, by
    # reference to these messages, and what came back.
    result = generation.generate(conversation.model, system_prompt, earlier_ids + [user_message.id],
                                 conversation_id=conversation.id, user_id=conversation.user_id,
                                 prompt_message_id=user_message.id, notice=turn_notice,
                                 dimensions=_dimensions(window, template, conversation))
    if result.ok:
        response_text, response_time = result.text, result.seconds
    elif client_id is not None and result.retryable:
        db.session.commit()   # the attempts stay on the record
        return jsonify({'error': _friendly(result), 'reply_failed': True, 'retry': True, 'saved': True,
                        'user_message_id': user_message.id}), 502
    elif client_id is not None:
        # Refused by the model or blocked by the provider's filter: trying
        # again won't help. A fixed reply points to crisis help.
        response_text, response_time = BLOCKED_REPLY, None
    else:
        # Today's page: a failure comes back as a friendly reply.
        response_text, response_time = _friendly(result), result.seconds

    assistant_message = Message(conversation_id=conversation_id, role='assistant', content=response_text,
                                timestamp=time.time(), response_time=response_time)
    db.session.add(assistant_message)
    db.session.flush()
    # The message shown in reply to this attempt (the model's text, or the
    # fixed reply when it refused); the row's status says which.
    result.generation.response_message_id = assistant_message.id
    # A reply the model wrote is checked too (not the fixed reply Cloze shows
    # when the model refused).
    if safety_mode and result.ok:
        safety_checks.enqueue_reply_check(conversation, assistant_message, provider_id, safety_mode,
                                          result.generation)
    conversation.updated_at = time.time()
    if result.ok and final_message.finishes(response_text, final_phrases):
        end_conversation(conversation, Conversation.COMPLETED, at=assistant_message.timestamp)
    elif max_turns and turns_remaining <= 0:
        end_conversation(conversation, Conversation.TURN_LIMIT)
    db.session.commit()
    return _send_result(conversation, user_message, assistant_message, max_turns=max_turns)


MESSAGE_LIMIT = 10_000
CLIENT_MESSAGE_ID = re.compile(r'[A-Za-z0-9-]{8,64}')
BLOCKED_REPLY = ("I can't reply to that here. If you're going through something hard right now, "
                 "you can call or text 988, or use Get help now.")


def _guard_scan(conversation, text, client_id):
    """CLOZE-Guard's keyword scan. Best-effort: a failure is logged loudly and
    never blocks the participant's message."""
    try:
        from ..services.guard import scan_and_escalate
        scan_and_escalate(current_user, conversation, text, client_message_id=client_id)
    except Exception:
        db.session.rollback()
        current_app.logger.critical("CLOZE-Guard scan failed", exc_info=True)


def _dimensions(window, template, conversation):
    """The study condition of a call, as ids only (no text): where it is in
    the study, and the exercise version its conversation started with."""
    values = {'study': window.provider_id if window else None, 'flow': window.flow_id if window else None,
              'group': window.phase_id if window else None, 'window': window.id if window else None,
              'exercise': template.flow_chat_id if template else None,
              'exercise_copy': template.id if template else None,
              'exercise_version': conversation.version_id}
    return {k: v for k, v in values.items() if v is not None} or None


UNAVAILABLE = (502, 503, 504, 529)


def _friendly(result):
    """What a participant is told when there's no reply."""
    if result.status == 'refusal':
        return "I wasn't able to generate a response to that. Could you try rephrasing?"
    if result.http_status in UNAVAILABLE:
        return ("I'm temporarily unavailable due to high demand. "
                "Please try sending your message again in a moment.")
    if result.http_status == 429:
        return "I'm receiving too many requests right now. Please wait a moment and try again."
    return ("Something went wrong on my end. Please try again, and if the problem persists, "
            "let your provider know.")


def _reply_to(user_message):
    """The model's reply to a participant message: the next assistant message
    before the participant's next message, if any."""
    following = (Message.query
                 .filter(Message.conversation_id == user_message.conversation_id, Message.id > user_message.id)
                 .order_by(Message.id).first())
    return following if following is not None and following.role == 'assistant' else None


def _send_result(conversation, user_message, reply, max_turns=None, repeat=False):
    result = {'response': reply.content, 'message_id': reply.id, 'user_message_id': user_message.id,
              'ended': conversation.ended_at is not None, 'end_reason': conversation.end_reason}
    if repeat:
        result['repeat'] = True
    # In a chat with a cast, the parts each speaker says (services/speakers.py).
    # 'response' stays the reply exactly as the model wrote it.
    template = db.session.get(ChatTemplate, conversation.template_id) if conversation.template_id else None
    if template is not None:
        cast, main = cast_for_template(template, conversation.user)
        parts = reply_parts(reply.content, cast, main, conversation.user)
        if parts:
            result['parts'] = parts
    if current_user.is_patient():
        if max_turns is None:
            max_turns = turn_limit(template, get_provider_id_for_patient(conversation.user_id))
        if max_turns:
            used = Message.query.filter_by(conversation_id=conversation.id, role='user').count()
            result['turns_remaining'] = max(0, max_turns - used)
            result['max_turns'] = max_turns
            result['turn_limit_reached'] = used >= max_turns
    return jsonify(result)


ENDED_MESSAGES = {
    Conversation.COMPLETED: "You've finished this exercise.",
    Conversation.TURN_LIMIT: 'This conversation has used all its turns.',
    Conversation.WINDOW_CLOSED: 'This chat window has closed.',
    Conversation.RESTARTED: 'This exercise was started over.',
}


@conv_bp.route("/api/conversations/<int:conversation_id>/start-over", methods=["POST"])
@login_required
def start_over(conversation_id):
    """Start an exercise over: this conversation ends as restarted and stays
    in the data, and a new one starts at once, with the exercise as it's saved
    now and the safety agreement carried over. Test participants only, for
    now (services/test_participants.py)."""
    if not current_user.is_test_participant:
        abort(404)
    conversation = db.session.get(Conversation, conversation_id)
    if (conversation is None or conversation.user_id != current_user.id or conversation.template_id is None
            or conversation.end_reason == Conversation.RESTARTED):
        abort(404)
    test_participants.sync(current_user)     # the exercise as it's saved now
    template = db.session.get(ChatTemplate, conversation.template_id)
    window = template.window if template is not None else None
    if template is None or window is None or not template.visible or not window.visible:
        return jsonify({'error': 'The study team has removed this exercise.'}), 404
    if readiness.hidden_from_participants(template, window.provider_id):
        db.session.commit()
        return jsonify({'error': "This exercise isn't ready to start. Study Design says why."}), 409
    restart(conversation)
    instructions, version = exercise_versions.opening(template, current_user)
    fresh = Conversation(
        user_id=current_user.id,
        title=template.title,
        model_id=template.model_id,
        system_prompt_id=template.system_prompt_id,
        system_prompt_content=instructions,
        window_id=window.id,
        template_id=template.id,
        consent_provided=bool(conversation.consent_provided),
        version_id=version.id,
    )
    db.session.add(fresh)
    db.session.flush()
    note_stored_from(fresh)
    db.session.commit()
    return jsonify({'conversation_id': fresh.id}), 201


def _ended_response(conversation):
    """403 for a send to an ended conversation, saying why it ended."""
    body = {
        'error': ENDED_MESSAGES.get(conversation.end_reason, 'This conversation has ended.'),
        'ended': True,
        'end_reason': conversation.end_reason,
    }
    if conversation.end_reason == Conversation.TURN_LIMIT:
        # Today's participant page shows its turn-limit notice for these.
        body['turn_limit_reached'] = True
        template = db.session.get(ChatTemplate, conversation.template_id) if conversation.template_id else None
        body['max_turns'] = turn_limit(template, get_provider_id_for_patient(conversation.user_id))
    return jsonify(body), 403


@conv_bp.route("/api/save_selection", methods=["POST"])
@login_required
def save_selection():
    data = request.json or {}
    try:
        conversation_id = int(data.get('conversation_id'))
    except (TypeError, ValueError):
        return jsonify({'error': 'conversation_id is required'}), 400
    conversation = db.get_or_404(Conversation, conversation_id)
    # Selections feed the window's report, which the provider and participant
    # read, so only save one against a conversation you can see.
    if not current_user.can_access_patient(conversation.user_id):
        abort(403)
    if current_user.is_patient() and not study_features.enabled(
            study_features.NOTEBOOK, get_provider_id_for_patient(current_user.id)):
        return jsonify({'error': "This study doesn't use the notebook."}), 403

    text, note = data.get('text'), data.get('note')
    if not isinstance(text, str) or not text.strip() or len(text) > SavedSelection.TEXT_LIMIT:
        return jsonify({'error': f'Saved text must be 1 to {SavedSelection.TEXT_LIMIT:,} characters.'}), 400
    if note is not None and (not isinstance(note, str) or len(note) > SavedSelection.NOTE_LIMIT):
        return jsonify({'error': f'Notes can be up to {SavedSelection.NOTE_LIMIT:,} characters.'}), 400
    # Today's pages send the ids as strings (from data attributes); keep them as numbers.
    message_ids = data.get('message_ids') or []
    if (not isinstance(message_ids, list) or len(message_ids) > 200
            or not all(isinstance(i, int) and not isinstance(i, bool)
                       or isinstance(i, str) and re.fullmatch(r'[0-9]{1,12}', i) for i in message_ids)):
        return jsonify({'error': 'message_ids must be a list of message ids'}), 400
    message_ids = [int(i) for i in message_ids]
    # Who said it, from a chat with a cast: kept only if it's a name in that
    # chat's cast now, spelled as the cast spells it.
    speaker_name = data.get('speaker_name')
    if speaker_name is not None and (not isinstance(speaker_name, str) or len(speaker_name) > 40):
        return jsonify({'error': 'speaker_name must be a speaker\'s name.'}), 400
    if speaker_name:
        template = db.session.get(ChatTemplate, conversation.template_id) if conversation.template_id else None
        cast, _ = cast_for_template(template, conversation.user) if template is not None else ([], None)
        speaker_name = next((s.name for s in cast if s.name.lower() == speaker_name.strip().lower()), None)

    selection = SavedSelection(
        user_id=current_user.id,
        conversation_id=conversation_id,
        selection_text=text,
        message_ids=json.dumps(message_ids),
        note=note or None,
        speaker_name=speaker_name or None,
    )
    db.session.add(selection)
    db.session.commit()
    return jsonify({'status': 'success', 'id': selection.id})

@conv_bp.route("/api/selections")
@login_required
def get_selections():
    # Providers can view a patient's selections
    patient_id = request.args.get('patient_id')
    if patient_id and (current_user.is_provider() or current_user.is_admin()):
        if not current_user.can_access_patient(int(patient_id)):
            abort(403)
        target_user = db.get_or_404(User, int(patient_id))
        selections = target_user.saved_selections.order_by(SavedSelection.created_at.desc()).limit(50).all()
    else:
        selections = current_user.saved_selections.order_by(SavedSelection.created_at.desc()).limit(50).all()
    conversation_titles = {}
    if selections:
        conv_ids = {s.conversation_id for s in selections}
        conversations = Conversation.query.filter(Conversation.id.in_(conv_ids)).all()
        for conv in conversations:
            if conv:
                conversation_titles[conv.id] = (conv.title or f"Conversation {conv.id}").strip() or f"Conversation {conv.id}"

    return jsonify([{
        'id': s.id,
        'text': s.selection_text,
        # 'note' is the participant's note or, failing that, the conversation's
        # title: today's pages read it as a label. The two separately:
        'note': s.note or conversation_titles.get(s.conversation_id) or f"Conversation {s.conversation_id}",
        'own_note': s.note,
        'conversation_title': conversation_titles.get(s.conversation_id),
        'conversation_id': s.conversation_id,
        'speaker_name': s.speaker_name,
        'created_at': s.created_at
    } for s in selections])



@conv_bp.route("/api/selections/<int:selection_id>", methods=["PUT"])
@login_required
def update_selection_note(selection_id):
    """The participant's own note on a saved line. Only its owner can change it."""
    selection = db.get_or_404(SavedSelection, selection_id)
    if selection.user_id != current_user.id:
        abort(403)
    note = (request.json or {}).get('note')
    if note is not None and not isinstance(note, str):
        return jsonify({'error': 'note must be text'}), 400
    note = (note or '').strip()
    if len(note) > SavedSelection.NOTE_LIMIT:
        return jsonify({'error': f'Notes can be up to {SavedSelection.NOTE_LIMIT} characters.'}), 400
    selection.note = note or None
    db.session.commit()
    return jsonify({'status': 'success', 'id': selection.id, 'own_note': selection.note})

@conv_bp.route("/api/selections/<int:selection_id>", methods=["DELETE"])
@login_required
def delete_selection(selection_id):
    selection = db.get_or_404(SavedSelection, selection_id)
    if selection.user_id != current_user.id:
        abort(403)

    db.session.delete(selection)
    db.session.commit()
    return jsonify({'status': 'deleted', 'id': selection_id})

# -------- Shared APIs: models & system prompts

@conv_bp.route("/api/models")
@login_required
def get_available_models():
    """Get available models based on connectivity and restrictions"""
    models = Model.query.filter_by(visible=True).all()
    available = []

    for model in models:
        model.is_available = model.check_availability()
        model.last_availability_check = time.time()

        if not model.is_available:
            continue

        # Admin-enforced provider-level model allowlist
        check_provider_id = None
        if current_user.is_patient():
            provider_assignment = ProviderPatient.query.filter_by(patient_id=current_user.id).first()
            if provider_assignment:
                check_provider_id = provider_assignment.provider_id
                # Provider-set per-patient restrictions
                settings = ProviderSettings.query.filter_by(
                    provider_id=provider_assignment.provider_id,
                    patient_id=current_user.id
                ).first()
                if settings and settings.allowed_models:
                    allowed = json.loads(settings.allowed_models)
                    if model.id not in allowed:
                        continue
        elif current_user.is_provider():
            check_provider_id = current_user.id

        if check_provider_id:
            flags = ProviderFeatureFlags.query.filter_by(provider_id=check_provider_id).first()
            if flags and flags.allowed_models:
                admin_allowed = json.loads(flags.allowed_models)
                if model.id not in admin_allowed:
                    continue

        available.append({'id': model.id, 'name': model.name, 'provider': model.provider})

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()

    print(f"Available models: {[m['name'] for m in available]}")
    return jsonify(available)

@conv_bp.route("/api/system_prompts")
@role_required('provider', 'admin')
def get_system_prompts():
    """The system prompts for the prompt pickers: for a researcher, the ones
    they may choose (utils/prompt_access.py, which every save checks too);
    for an admin, every visible prompt. Participants get 403: no participant
    page uses this, and each entry carries the prompt's full text."""
    if current_user.is_provider():
        prompts = prompts_for_provider(current_user.id)
    else:
        prompts = SystemPrompt.query.filter_by(visible=True).all()

    from prompts.registry import PromptRegistry
    registry = PromptRegistry.instance()

    result = []
    for p in prompts:
        entry = {
            'id': p.id,
            'name': p.name,
            'content': p.content,
            'domain_prompt_id': p.domain_prompt_id,
        }
        # Enrich with domain metadata if linked
        if p.domain_prompt_id:
            domain = registry.get_domain_prompt(p.domain_prompt_id)
            if domain:
                entry['description'] = domain.description
                entry['tags'] = domain.tags
        result.append(entry)

    return jsonify(result)


@conv_bp.route("/api/user/settings-flags")
@login_required
def get_user_settings_flags():
    """Feature flags relevant to the current user's role."""
    provider_id = None
    if current_user.is_patient():
        provider_id = get_provider_id_for_patient(current_user.id)
    elif current_user.is_provider():
        provider_id = current_user.id

    flags = {
        'users_can_save_selections': study_features.enabled(study_features.NOTEBOOK, provider_id),
        'require_safety_plan': (study_features.enabled(study_features.SAFETY_PLAN, provider_id)
                                and not current_user.is_test_participant),
        'enable_nlp_report': get_effective_setting('enable_nlp_report', provider_id, True),
    }
    if current_user.is_provider():
        flags['providers_can_set_custom_prompts'] = get_effective_setting('allow_custom_prompts', current_user.id, True)
    return jsonify(flags)


@conv_bp.route("/api/safety-disclaimer")
@login_required
def get_safety_disclaimer():
    """Get the safety disclaimer HTML for the current patient's provider."""
    provider_id = None
    if current_user.is_patient():
        provider_id = get_provider_id_for_patient(current_user.id)
    elif current_user.is_provider():
        provider_id = current_user.id

    if provider_id:
        flags = ProviderFeatureFlags.query.filter_by(provider_id=provider_id).first()
        if flags and flags.safety_disclaimer_text:
            raw = flags.safety_disclaimer_text
            # Check if it's JSON blocks (new format) or raw HTML (legacy)
            try:
                blocks = json.loads(raw)
                if isinstance(blocks, list):
                    html = _compile_disclaimer_blocks(blocks)
                    return jsonify({'text': html, 'custom': True})
            except (json.JSONDecodeError, TypeError):
                pass
            # Legacy raw HTML
            return jsonify({'text': raw, 'custom': True})

    return jsonify({'text': None, 'custom': False})


def _compile_disclaimer_blocks(blocks):
    """Compile disclaimer blocks to HTML (server-side rendering)."""
    import re

    def boldify(text):
        escaped = text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
        return re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', escaped)

    parts = []
    for block in blocks:
        btype = block.get('type', 'text')
        content = block.get('content', '')

        if btype == 'text':
            parts.append(f'<p class="mb-4 text-sm leading-relaxed text-stone-700">{boldify(content)}</p>')
        elif btype == 'warning':
            title = block.get('title', 'Warning')
            lines = content.split('\n')
            list_items = [l for l in lines if l.strip().startswith('-')]
            plain = [l for l in lines if not l.strip().startswith('-')]
            html = '<div class="rounded-lg border-l-4 border-amber-400 bg-amber-50 p-4 my-4">'
            html += f'<h3 class="text-sm font-semibold text-amber-800 mb-2">{boldify(title)}</h3>'
            if plain:
                html += f'<p class="text-sm text-amber-900 mb-2">{boldify(" ".join(plain))}</p>'
            if list_items:
                html += '<ul class="list-disc pl-5 text-sm text-amber-900 space-y-1">'
                for li in list_items:
                    html += f'<li>{boldify(li.strip().lstrip("- "))}</li>'
                html += '</ul>'
            html += '</div>'
            parts.append(html)
        elif btype == 'alert':
            title = block.get('title', 'Alert')
            html = '<div class="rounded-lg border-l-4 border-red-500 bg-red-50 p-4 my-4">'
            html += f'<h3 class="text-sm font-semibold text-red-900 mb-2">{boldify(title)}</h3>'
            html += f'<p class="text-sm text-red-900">{boldify(content)}</p>'
            html += '</div>'
            parts.append(html)
        elif btype == 'checkbox':
            html = '<div class="mt-5 pt-5 border-t border-stone-200">'
            html += '<label class="flex items-start gap-2.5 cursor-pointer select-none">'
            html += '<input type="checkbox" id="safetyAcknowledge" class="mt-0.5 h-4 w-4 cursor-pointer rounded border-stone-300 text-cloze-indigo focus:ring-cloze-indigo">'
            html += f'<span class="text-sm text-stone-700">{boldify(content)}</span>'
            html += '</label></div>'
            parts.append(html)

    return '\n'.join(parts)


@conv_bp.route("/api/prompts/domains")
@login_required
def get_domain_prompts():
    """Get all domain prompts with metadata for the provider UI."""
    from prompts.registry import PromptRegistry
    registry = PromptRegistry.instance()

    result = []
    for domain in registry.list_domain_prompts():
        # Find the corresponding SystemPrompt row (if seeded)
        sp = SystemPrompt.query.filter_by(domain_prompt_id=domain.id).first()
        result.append({
            'id': domain.id,
            'name': domain.name,
            'description': domain.description,
            'tags': domain.tags,
            'system_prompt_id': sp.id if sp else None,
        })

    return jsonify(result)
