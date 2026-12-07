"""Safety checks (.docs/roadmap/safety-checks.md): one row per check of a
participant's message (is the participant at risk?) or of an AI reply (did
the AI say something harmful?).

A check is a row before it's a call: it's written, pending, with the message
it's about, so a crash, a deploy or a provider outage can delay a check but
not lose it. The worker (services/safety/worker.py) claims pending rows, runs
them, and writes the verdict once. A finished row is never changed; checking
again with a new classifier version adds a row (rerun_of_id)."""
import time

from ..extensions import db


class SafetyCheck(db.Model):
    __tablename__ = 'safety_checks'

    KIND_MESSAGE, KIND_REPLY = 'message', 'reply'
    PENDING, RUNNING, DONE, FAILED = 'pending', 'running', 'done', 'failed'
    MODE_RECORD, MODE_ALERT = 'record', 'alert'

    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(16), nullable=False)
    # Where it belongs. SET NULL, never CASCADE: a verdict is research data.
    conversation_id = db.Column(db.Integer, db.ForeignKey('conversations.id', ondelete='SET NULL'),
                                nullable=True, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    provider_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    # The participant's message, or for a reply check the assistant message.
    message_id = db.Column(db.Integer, db.ForeignKey('messages.id', ondelete='SET NULL'), nullable=True, index=True)
    # The model call that wrote the reply (reply checks).
    generation_id = db.Column(db.Integer, db.ForeignKey('generations.id', ondelete='SET NULL'), nullable=True)

    status = db.Column(db.String(16), nullable=False, default=PENDING)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    lease_until = db.Column(db.Float, nullable=True)
    next_attempt_at = db.Column(db.Float, nullable=True)
    error = db.Column(db.Text, nullable=True)          # the last attempt's, while trying and when failed
    created_at = db.Column(db.Float, nullable=False, default=lambda: time.time())
    done_at = db.Column(db.Float, nullable=True)

    # The study's setting when the check was written.
    mode = db.Column(db.String(16), nullable=False, default=MODE_RECORD)
    # The classifier version: the model, and the prompt's sha256.
    classifier_model_id = db.Column(db.Integer, db.ForeignKey('models.id', ondelete='SET NULL'), nullable=True)
    prompt_sha256 = db.Column(db.String(64), nullable=True)
    # The model call whose answer is the verdict.
    classifier_generation_id = db.Column(db.Integer, db.ForeignKey('generations.id', ondelete='SET NULL'),
                                         nullable=True)

    # The verdict. A message check has a level and marks; a reply check says
    # whether it's harmful, and in which categories.
    level = db.Column(db.String(32), nullable=True)
    harmful = db.Column(db.Boolean, nullable=True)
    categories = db.Column(db.Text, nullable=True)     # JSON list: marks, or reply categories
    evidence = db.Column(db.Text, nullable=True)       # JSON list of quotes, each checked against the text
    reason = db.Column(db.Text, nullable=True)

    escalation_event_id = db.Column(db.Integer, db.ForeignKey('escalation_events.id', ondelete='SET NULL'),
                                    nullable=True)
    rerun_of_id = db.Column(db.Integer, db.ForeignKey('safety_checks.id', ondelete='SET NULL'), nullable=True)

    __table_args__ = (db.Index('ix_safety_checks_claim', 'status', 'next_attempt_at'),)


class WorkerHeartbeat(db.Model):
    """A worker process says it's alive. The admin dashboard shows the age of
    the newest beat; an alarm can watch it later."""
    __tablename__ = 'worker_heartbeats'

    name = db.Column(db.String(128), primary_key=True)   # lane:host:pid
    lane = db.Column(db.String(32), nullable=False)
    started_at = db.Column(db.Float, nullable=False)
    beat_at = db.Column(db.Float, nullable=False)
    version = db.Column(db.String(64), nullable=True)
