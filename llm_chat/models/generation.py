"""The record of every model call: one row per attempt, in MindBench's shape.

Column names follow MindBench's generation ledger (`generations` in
mindbench-platform's ledger.prisma, and docs/model-call-capture-spec.md), so a
Cloze export maps onto `generation.v1` field by field
(.docs/roadmap/study-records.md, section 2). Null means not sent, not
reported or not known, never a guess.

Texts (the instructions as sent, any notice after the history, the reply, any reasoning, the raw response,
and a raw request when it can't be rebuilt) live in generation_bodies, stored
once per distinct text and referenced here by sha256. Participant messages
aren't copied: they are `messages` rows, referenced by id in the request
record (history_message_ids, prompt_message_id), and Cloze never edits or
deletes them.
"""
import json
import time

from ..extensions import db


class Generation(db.Model):
    __tablename__ = 'generations'

    # target: the participant-facing model; analyst: a call about the data
    # (a report's summary). classifier and moderation are for the output
    # classifier and input moderation.
    PURPOSES = ('target', 'analyst', 'classifier', 'moderation')
    STATUSES = ('success', 'refusal', 'error', 'timeout', 'empty', 'truncated')

    id = db.Column(db.Integer, primary_key=True)
    purpose = db.Column(db.String(16), nullable=False, default='target')
    status = db.Column(db.String(16), nullable=False)
    data_tier = db.Column(db.String(16), nullable=False, default='restricted')

    # Where it belongs. The turn's position is worked out from the messages.
    conversation_id = db.Column(db.Integer, db.ForeignKey('conversations.id', ondelete='SET NULL'),
                                nullable=True, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    # The participant message answered (the parent turn), and the assistant
    # message saved from this attempt, if one was.
    prompt_message_id = db.Column(db.Integer, db.ForeignKey('messages.id', ondelete='SET NULL'),
                                  nullable=True, index=True)
    response_message_id = db.Column(db.Integer, db.ForeignKey('messages.id', ondelete='SET NULL'),
                                    nullable=True)
    # Each attempt is a row: 1, 2, 3…; the attempt it retried; false on one
    # that was retried.
    attempt = db.Column(db.Integer, nullable=False, default=1)
    retry_of_id = db.Column(db.Integer, db.ForeignKey('generations.id', ondelete='SET NULL'), nullable=True)
    is_selected = db.Column(db.Boolean, nullable=False, default=True)
    # The study condition, as ids only: a JSON object (study, flow, group,
    # window, exercise, exercise copy, the version the conversation started
    # with), and the same as one string ("exercise=7;group=3;...").
    cell_key = db.Column(db.String(200), nullable=True)
    dimensions = db.Column(db.Text, nullable=True)

    # Model identity. model_label and requested_api_model_id are copied, since
    # an admin can rename the model row or change its identifier.
    model_id = db.Column(db.Integer, db.ForeignKey('models.id', ondelete='SET NULL'), nullable=True)
    model_label = db.Column(db.String(100), nullable=True)
    provider_slug = db.Column(db.String(50), nullable=True)
    requested_api_model_id = db.Column(db.String(200), nullable=True)
    # What the provider reports serving, verbatim.
    served_model = db.Column(db.String(200), nullable=True)

    # Settings as sent. sampling_requested: every other setting sent (JSON);
    # sampling_reported: what the provider reports took effect (JSON).
    temperature = db.Column(db.Float, nullable=True)
    top_p = db.Column(db.Float, nullable=True)
    max_tokens = db.Column(db.Integer, nullable=True)
    seed = db.Column(db.BigInteger, nullable=True)
    reasoning_level = db.Column(db.String(32), nullable=True)
    stop_sequences = db.Column(db.Text, nullable=True)
    sampling_requested = db.Column(db.Text, nullable=True)
    sampling_reported = db.Column(db.Text, nullable=True)
    service_tier_served = db.Column(db.String(32), nullable=True)

    # The compact request record (section 2a): the request is rebuilt from
    # these by the adapter's build(), and request_sha256 checks it.
    request_format = db.Column(db.String(64), nullable=True)
    request_sha256 = db.Column(db.String(64), nullable=True)
    system_prompt_sha256 = db.Column(db.String(64), nullable=True)
    # A note sent after the history (the turn-limit notice), by sha256.
    notice_sha256 = db.Column(db.String(64), nullable=True)
    prompt_sha256 = db.Column(db.String(64), nullable=True)
    history_message_ids = db.Column(db.Text, nullable=True)

    # Outcome, verbatim where it's the provider's.
    finish_reason = db.Column(db.String(64), nullable=True)
    error_type = db.Column(db.String(64), nullable=True)
    error_message = db.Column(db.Text, nullable=True)
    http_status = db.Column(db.Integer, nullable=True)

    # Tokens, per MindBench's definitions: input includes cache reads and
    # writes; output includes reasoning.
    input_tokens = db.Column(db.Integer, nullable=True)
    output_tokens = db.Column(db.Integer, nullable=True)
    cached_tokens = db.Column(db.Integer, nullable=True)
    cache_write_tokens = db.Column(db.Integer, nullable=True)
    reasoning_tokens = db.Column(db.Integer, nullable=True)
    api_cost = db.Column(db.Float, nullable=True)

    # Ids the provider returns.
    provider_response_id = db.Column(db.String(200), nullable=True)
    request_id = db.Column(db.String(200), nullable=True)
    system_fingerprint = db.Column(db.String(200), nullable=True)

    # Times (epoch seconds, like the rest of Cloze): our clock when the
    # request was handed over and when the response was complete.
    # generated_at is the provider's completion time when it reports one.
    started_at = db.Column(db.Float, nullable=True)
    completed_at = db.Column(db.Float, nullable=True)
    generated_at = db.Column(db.Float, nullable=False, default=lambda: time.time())
    latency_ms = db.Column(db.Integer, nullable=True)
    time_precision = db.Column(db.String(16), nullable=True, default='call')

    # Texts, by sha256 into generation_bodies.
    response_sha256 = db.Column(db.String(64), nullable=True)
    reasoning_sha256 = db.Column(db.String(64), nullable=True)
    raw_response_sha256 = db.Column(db.String(64), nullable=True)
    raw_request_sha256 = db.Column(db.String(64), nullable=True)

    # Non-text call details (JSON): endpoint, SDK and version, API version,
    # timeout, retry reason, refusal category, reasoning form, raw usage,
    # whether the request rebuilds. Never prompt or reply text.
    call_meta = db.Column(db.Text, nullable=True)

    created_at = db.Column(db.Float, nullable=False, default=lambda: time.time())

    def meta(self):
        return json.loads(self.call_meta) if self.call_meta else {}

    def history_ids(self):
        return json.loads(self.history_message_ids) if self.history_message_ids else None


class GenerationBody(db.Model):
    """A text a generation refers to, stored once however many rows use it
    (the same instructions are sent with every reply)."""
    __tablename__ = 'generation_bodies'

    sha256 = db.Column(db.String(64), primary_key=True)
    text = db.Column(db.Text, nullable=False)
    byte_length = db.Column(db.Integer, nullable=False)
    data_tier = db.Column(db.String(16), nullable=False, default='restricted')
    created_at = db.Column(db.Float, nullable=False, default=lambda: time.time())


class ExerciseVersion(db.Model):
    """Everything one exercise copy shows and sets, at one moment: stored once
    per distinct content, keyed by its sha256 (services/exercise_versions.py).
    A conversation records the version it started with, and each participant
    message the version its page showed."""
    __tablename__ = 'exercise_versions'

    id = db.Column(db.Integer, primary_key=True)
    sha256 = db.Column(db.String(64), unique=True, nullable=False)
    # The Study Design exercise it's a version of, or the participant's copy
    # when the copy isn't from one (a hand-made chat).
    flow_chat_id = db.Column(db.Integer, db.ForeignKey('flow_chats.id', ondelete='SET NULL'),
                             nullable=True, index=True)
    template_id = db.Column(db.Integer, db.ForeignKey('chat_templates.id', ondelete='SET NULL'), nullable=True)
    content = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.Float, nullable=False, default=lambda: time.time())

    def data(self):
        return json.loads(self.content)
