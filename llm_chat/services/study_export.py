"""The study export: everything a research team needs to analyse its study,
in one ZIP, built on request and never stored (.docs/roadmap/study-records.md,
section 5).

Who's in it: the researcher's own participants. Test participants and
accounts left out of the study's data are listed in participants.csv, with
why, but nothing they wrote is exported. Participants appear only by a
random id (users.participant_uuid), never by username.

The files are described in README.txt (README below). generations.jsonl holds
MindBench generation.v1 rows, one per line, for conversations that started
on 0.9.0 or later: each participant message as a `user`/`scripted` row, and
each model call as a `target` row. A request is rebuilt from its record
into requests.jsonl, since generation.v1 has no field for it.
"""
import csv
import io
import json
import time
import uuid
import zipfile
from datetime import datetime, timezone

from flask import current_app

from .. import __version__
from ..extensions import db
from ..models import (AuditLog, ChatTemplate, ChatWindow, Conversation, ExerciseVersion, FlowEnrollment,
                      FlowPhase, Generation, GenerationBody, Message, StudyFlow, User)
from .generation import capture, record

FORMAT = "cloze.study-export.v1"
# The audit log's Study Design entries: what was changed in the study, when.
STUDY_TARGETS = ("study_flow", "flow_phase", "flow_chat", "provider_feature_flags", "system_prompt",
                 "speaker", "guide", "media_asset")
STUDY_ACTIONS_LEFT_OUT = ("patients_enrolled", "patient_unenrolled")   # in enrollments.csv instead


def iso(epoch):
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Export:
    def __init__(self, researcher, instance):
        self.researcher = researcher
        self.instance = instance
        self.bodies = {}

    def key(self, kind, id_):
        return f"cloze:{self.instance}:{kind}:{id_}" if id_ is not None else None

    def body(self, sha):
        if sha is None:
            return None
        if sha not in self.bodies:
            found = db.session.get(GenerationBody, sha)
            self.bodies[sha] = found.text if found is not None else None
        return self.bodies[sha]

    # ── Who and what ──

    def gather(self):
        ids = [pp.patient_id for pp in self.researcher.patients]
        self.people = (User.query.filter(User.id.in_(ids), User.role == "user").order_by(User.id).all()
                       if ids else [])
        for person in self.people:
            if not person.participant_uuid:
                person.participant_uuid = str(uuid.uuid4())
        self.uuid = {p.id: p.participant_uuid for p in self.people}
        self.included = {p.id for p in self.people if not p.is_test and p.excluded_at is None}

        windows = ChatWindow.query.filter(ChatWindow.provider_id == self.researcher.id).all()
        self.windows = {w.id: w for w in windows}
        self.phases = {p.id: p for p in FlowPhase.query.join(StudyFlow).filter(
            StudyFlow.provider_id == self.researcher.id)}
        self.flows = {f.id: f for f in StudyFlow.query.filter_by(provider_id=self.researcher.id)}
        self.conversations = (Conversation.query.filter(
            Conversation.user_id.in_(list(self.included)), Conversation.window_id.in_(list(self.windows)))
            .order_by(Conversation.id).all() if self.included and self.windows else [])
        conv_ids = [c.id for c in self.conversations]
        messages = (Message.query.filter(Message.conversation_id.in_(conv_ids))
                    .order_by(Message.conversation_id, Message.timestamp, Message.id).all() if conv_ids else [])
        self.messages = {}
        for m in messages:
            self.messages.setdefault(m.conversation_id, []).append(m)
        self.turn = {m.id: i for msgs in self.messages.values() for i, m in enumerate(msgs)}
        self.message_by_id = {m.id: m for m in messages}
        self.generations = (Generation.query.filter(Generation.conversation_id.in_(conv_ids))
                            .order_by(Generation.id).all() if conv_ids else [])
        self.reply_generation = {g.response_message_id: g for g in self.generations
                                 if g.response_message_id is not None and g.is_selected}
        self.templates = {t.id: t for t in ChatTemplate.query.filter(
            ChatTemplate.id.in_({c.template_id for c in self.conversations if c.template_id}))} \
            if self.conversations else {}
        version_ids = ({c.version_id for c in self.conversations if c.version_id}
                       | {m.version_id for m in messages if m.version_id})
        self.versions = (ExerciseVersion.query.filter(ExerciseVersion.id.in_(version_ids))
                         .order_by(ExerciseVersion.id).all() if version_ids else [])
        self.enrollments = (FlowEnrollment.query.filter(FlowEnrollment.flow_id.in_(list(self.flows)),
                                                        FlowEnrollment.patient_id.in_(list(self.uuid)))
                            .order_by(FlowEnrollment.id).all() if self.flows and self.uuid else [])
        self.changes = (AuditLog.query.filter(AuditLog.actor_id == self.researcher.id,
                                              AuditLog.target_type.in_(STUDY_TARGETS),
                                              AuditLog.action.notin_(STUDY_ACTIONS_LEFT_OUT))
                        .order_by(AuditLog.created_at, AuditLog.id).all())

    # ── generation.v1 rows ──

    def sent_prompt(self, g):
        """The participant's turn as it was sent: the last user message of the
        request, with any messages it was joined to."""
        history = g.history_ids()
        if not history:
            return None
        try:
            msgs = record.load_history(history)
        except record.RebuildMismatch:
            return None
        joined = record.join_runs(record.entries(msgs))
        return joined[-1]["content"] if joined and joined[-1]["role"] == "user" else None

    def generation_row(self, g):
        meta = g.meta()
        prompt = self.message_by_id.get(g.prompt_message_id)
        turn = self.turn.get(g.response_message_id)
        if turn is None and prompt is not None:
            turn = self.turn.get(prompt.id, -1) + 1
        raw = self.body(g.raw_response_sha256)
        retry_of = db.session.get(Generation, g.retry_of_id) if g.retry_of_id else None
        row = {
            "key": self.key("gen", g.id),
            "purpose": g.purpose,
            "status": g.status,
            "conversation_key": self.key("conv", g.conversation_id),
            "turn_index": turn,
            "parent_key": self.key("msg", g.prompt_message_id),
            "is_selected": bool(g.is_selected),
            "cell_key": g.cell_key,
            "dimensions": json.loads(g.dimensions) if g.dimensions else None,
            "prompt_text": self.sent_prompt(g),
            "prompt_sha256": g.prompt_sha256,
            "system_prompt_text": self.body(g.system_prompt_sha256),
            "system_prompt_sha256": g.system_prompt_sha256,
            "participant_uuid": self.uuid.get(g.user_id),
            "model": {"label": g.model_label or "unknown", "api_model_id": g.requested_api_model_id or "unknown",
                      "provider": g.provider_slug, "served_model": g.served_model},
            "params": {"temperature": g.temperature, "top_p": g.top_p, "max_tokens": g.max_tokens, "seed": g.seed,
                       "reasoning_level": g.reasoning_level,
                       "stop_sequences": json.loads(g.stop_sequences) if g.stop_sequences else [],
                       "requested": json.loads(g.sampling_requested) if g.sampling_requested else None,
                       "reported": json.loads(g.sampling_reported) if g.sampling_reported else None},
            "finish_reason": g.finish_reason,
            "error_type": g.error_type,
            "error_message": g.error_message,
            "usage": {"input_tokens": g.input_tokens, "output_tokens": g.output_tokens,
                      "cached_tokens": g.cached_tokens, "reasoning_tokens": g.reasoning_tokens},
            "latency_ms": g.latency_ms,
            "api_cost": g.api_cost,
            "provider_response_id": g.provider_response_id,
            "system_fingerprint": g.system_fingerprint,
            "attempt": g.attempt,
            "generated_at": iso(g.generated_at),
            "data_tier": g.data_tier,
            "response_text": self.body(g.response_sha256),
            "raw_response": json.loads(raw) if raw else None,
            "reasoning_text": self.body(g.reasoning_sha256),
            # What generation.v1 has no field for yet (MindBench's capture spec).
            "surface_meta": {"cloze": {
                "retry_of_key": self.key("gen", retry_of.id) if retry_of else None,
                "retry_reason": meta.get("retry_reason"),
                "response_message_key": self.key("msg", g.response_message_id),
                "http_status": g.http_status, "request_id": g.request_id,
                "cache_write_tokens": g.cache_write_tokens,
                "service_tier_served": g.service_tier_served,
                "started_at": iso(g.started_at), "completed_at": iso(g.completed_at),
                "time_precision": g.time_precision,
                "request_format": g.request_format, "request_sha256": g.request_sha256,
                "request_rebuilds": meta.get("request_rebuilds"),
                "notice_sha256": g.notice_sha256,
                "history": g.history_ids(), "history_left_out": meta.get("history_left_out"),
                "refusal_category": meta.get("refusal_category"), "reasoning_form": meta.get("reasoning_form"),
                "endpoint": meta.get("endpoint"), "sdk": meta.get("sdk"), "api_version": meta.get("api_version"),
            }},
        }
        return row

    def user_row(self, m, conv, previous):
        parent = self.reply_generation.get(previous.id) if previous is not None else None
        return {
            "key": self.key("msg", m.id),
            "purpose": "user",
            "status": "scripted",
            "conversation_key": self.key("conv", conv.id),
            "turn_index": self.turn[m.id],
            "parent_key": self.key("gen", parent.id) if parent is not None else None,
            "is_selected": True,
            "prompt_text": m.content,
            "prompt_sha256": capture.sha256(m.content),
            "participant_uuid": self.uuid.get(conv.user_id),
            "generated_at": iso(m.timestamp),
            "data_tier": "restricted",
            "surface_meta": {"cloze": {"version_shown": m.version_id}},
        }

    def jsonl_rows(self):
        """generation.v1 rows for conversations that started on 0.9.0 or later
        (they have a version); older ones are in the CSVs only."""
        versioned = [c for c in self.conversations if c.version_id]
        by_conv = {}
        for g in self.generations:
            by_conv.setdefault(g.conversation_id, []).append(g)
        rows = []
        for conv in versioned:
            msgs = self.messages.get(conv.id, [])
            for i, m in enumerate(msgs):
                if m.role == "user":
                    rows.append(self.user_row(m, conv, msgs[i - 1] if i else None))
            rows.extend(self.generation_row(g) for g in by_conv.get(conv.id, []))
        return rows

    def request_rows(self, rows):
        out = []
        for row in rows:
            if row["purpose"] == "user":
                continue
            g = db.session.get(Generation, int(row["key"].rsplit(":", 1)[1]))
            try:
                out.append({"key": row["key"], "raw_request": record.rebuild(g)})
            except record.RebuildMismatch as e:
                out.append({"key": row["key"], "raw_request": None, "error": str(e)})
        return out

    # ── CSVs ──

    def participants_csv(self):
        enrolled = {}
        for e in self.enrollments:
            enrolled.setdefault(e.patient_id, []).append(e)
        rows = []
        for p in self.people:
            mine = enrolled.get(p.id, [])
            active = [e for e in mine if e.is_active]
            convs = [c for c in self.conversations if c.user_id == p.id]
            rows.append({
                "participant": p.participant_uuid,
                "in_study": bool(active),
                "first_enrolled_at": iso(min((e.enrolled_at for e in mine if e.enrolled_at), default=None)),
                "test_participant": bool(p.is_test),
                "left_out": p.excluded_at is not None,
                "left_out_reason": p.exclusion_reason,
                "left_out_at": iso(p.excluded_at),
                "data_exported": p.id in self.included,
                "conversations": len(convs),
                "first_conversation_at": iso(min((c.created_at for c in convs if c.created_at), default=None)),
                "conversations_without_version": sum(1 for c in convs if not c.version_id),
            })
        return rows

    def enrollments_csv(self):
        return [{"participant": self.uuid[e.patient_id], "flow_id": e.flow_id,
                 "flow_name": self.flows[e.flow_id].name if e.flow_id in self.flows else None,
                 "enrolled_at": iso(e.enrolled_at), "status": e.status or FlowEnrollment.STATUS_ACTIVE,
                 "withdrawn_at": iso(e.withdrawn_at)} for e in self.enrollments]

    def conversations_csv(self):
        rows = []
        for c in self.conversations:
            window = self.windows.get(c.window_id)
            template = self.templates.get(c.template_id)
            phase = self.phases.get(window.phase_id) if window and window.phase_id else None
            msgs = self.messages.get(c.id, [])
            rows.append({
                "conversation": self.key("conv", c.id), "participant": self.uuid[c.user_id],
                "group_id": window.phase_id if window else None, "group_name": phase.name if phase else None,
                "group_label": window.phase_label if window else None,
                "exercise_id": template.flow_chat_id if template else None, "exercise_copy": c.template_id,
                "title": c.title, "started_at": iso(c.created_at), "consent_given": bool(c.consent_provided),
                "ended_at": iso(c.ended_at), "end_reason": c.end_reason,
                "participant_turns": sum(1 for m in msgs if m.role == "user"), "messages": len(msgs),
                "version_at_start": c.version_id,
            })
        return rows

    def messages_csv(self):
        rows = []
        for c in self.conversations:
            for m in self.messages.get(c.id, []):
                g = self.reply_generation.get(m.id)
                rows.append({
                    "message": self.key("msg", m.id), "conversation": self.key("conv", c.id),
                    "participant": self.uuid[c.user_id], "turn_index": self.turn[m.id], "role": m.role,
                    "sent_at": iso(m.timestamp), "text": m.content,
                    "version_shown": m.version_id if m.role == "user" else None,
                    "generation": self.key("gen", g.id) if g is not None else None,
                    "reply_seconds": m.response_time if m.role == "assistant" else None,
                })
        return rows

    def generations_csv(self):
        rows = []
        for g in self.generations:
            dims = json.loads(g.dimensions) if g.dimensions else {}
            rows.append({
                "generation": self.key("gen", g.id), "conversation": self.key("conv", g.conversation_id),
                "participant": self.uuid.get(g.user_id), "prompt_message": self.key("msg", g.prompt_message_id),
                "response_message": self.key("msg", g.response_message_id), "attempt": g.attempt,
                "retry_of": self.key("gen", g.retry_of_id), "is_selected": bool(g.is_selected),
                "purpose": g.purpose, "status": g.status, "finish_reason": g.finish_reason,
                "error_type": g.error_type, "http_status": g.http_status, "model_label": g.model_label,
                "provider": g.provider_slug, "requested_model": g.requested_api_model_id,
                "served_model": g.served_model, "temperature": g.temperature, "max_tokens": g.max_tokens,
                "input_tokens": g.input_tokens, "output_tokens": g.output_tokens, "cached_tokens": g.cached_tokens,
                "cache_write_tokens": g.cache_write_tokens, "reasoning_tokens": g.reasoning_tokens,
                "latency_ms": g.latency_ms, "started_at": iso(g.started_at), "completed_at": iso(g.completed_at),
                "request_format": g.request_format, "request_sha256": g.request_sha256,
                "system_prompt_sha256": g.system_prompt_sha256, "exercise_version": dims.get("exercise_version"),
                "history_left_out": g.meta().get("history_left_out", 0),
            })
        return rows

    def versions_csv(self):
        rows = []
        for v in self.versions:
            d = v.data()
            rows.append({"version": v.id, "sha256": v.sha256, "exercise_id": v.flow_chat_id,
                         "exercise_copy": v.template_id, "title": d.get("title"),
                         "model": (d.get("model") or {}).get("identifier"), "length": d.get("length"),
                         "instructions_sha256": (d.get("instructions") or {}).get("sha256"),
                         "first_seen_at": iso(v.created_at)})
        return rows

    def changes_csv(self):
        return [{"when": iso(a.created_at), "action": a.action, "target_type": a.target_type,
                 "target_id": a.target_id, "details": a.details} for a in self.changes]


def _csv(rows, columns):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=columns, extrasaction="raise")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: ("" if v is None else v) for k, v in row.items()})
    return ("﻿" + out.getvalue()).encode("utf-8")   # a BOM, so spreadsheets read UTF-8


def _jsonl(rows):
    return "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows).encode("utf-8")


CSV_COLUMNS = {
    "participants.csv": ["participant", "in_study", "first_enrolled_at", "test_participant", "left_out",
                         "left_out_reason", "left_out_at", "data_exported", "conversations",
                         "first_conversation_at", "conversations_without_version"],
    "enrollments.csv": ["participant", "flow_id", "flow_name", "enrolled_at", "status", "withdrawn_at"],
    "conversations.csv": ["conversation", "participant", "group_id", "group_name", "group_label", "exercise_id",
                          "exercise_copy", "title", "started_at", "consent_given", "ended_at", "end_reason",
                          "participant_turns", "messages", "version_at_start"],
    "messages.csv": ["message", "conversation", "participant", "turn_index", "role", "sent_at", "text",
                     "version_shown", "generation", "reply_seconds"],
    "generations.csv": ["generation", "conversation", "participant", "prompt_message", "response_message",
                        "attempt", "retry_of", "is_selected", "purpose", "status", "finish_reason", "error_type",
                        "http_status", "model_label", "provider", "requested_model", "served_model",
                        "temperature", "max_tokens", "input_tokens", "output_tokens", "cached_tokens",
                        "cache_write_tokens", "reasoning_tokens", "latency_ms", "started_at", "completed_at",
                        "request_format", "request_sha256", "system_prompt_sha256", "exercise_version",
                        "history_left_out"],
    "exercise_versions.csv": ["version", "sha256", "exercise_id", "exercise_copy", "title", "model", "length",
                              "instructions_sha256", "first_seen_at"],
    "study_changes.csv": ["when", "action", "target_type", "target_id", "details"],
}


def build(researcher, now=None):
    """(the ZIP's bytes, a summary of what's in it). Gives participants who
    have none an export id (users.participant_uuid): the caller commits."""
    now = time.time() if now is None else now
    export = Export(researcher, current_app.config.get("CLOZE_INSTANCE") or "cloze")
    export.gather()
    rows = export.jsonl_rows()
    tables = {
        "participants.csv": export.participants_csv(), "enrollments.csv": export.enrollments_csv(),
        "conversations.csv": export.conversations_csv(), "messages.csv": export.messages_csv(),
        "generations.csv": export.generations_csv(), "exercise_versions.csv": export.versions_csv(),
        "study_changes.csv": export.changes_csv(),
    }
    summary = {"participants": len(export.people), "participants_exported": len(export.included),
               "conversations": len(export.conversations),
               "messages": sum(len(m) for m in export.messages.values()),
               "generations": len(export.generations), "generation_rows": len(rows)}
    manifest = {
        "format": FORMAT, "cloze_version": __version__, "instance": export.instance,
        "exported_at": iso(now), "run_key": f"cloze:{export.instance}:study:{researcher.id}",
        "contract": {"generations.jsonl": "generation.v1 (one $defs/generation row per line)"},
        "counts": summary,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("README.txt", README.format(instance=export.instance, exported_at=iso(now),
                                               version=__version__))
        z.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
        for name, table in tables.items():
            z.writestr(name, _csv(table, CSV_COLUMNS[name]))
        z.writestr("generations.jsonl", _jsonl(rows))
        z.writestr("requests.jsonl", _jsonl(export.request_rows(rows)))
        z.writestr("exercise_versions.json", json.dumps(
            [{"version": v.id, "sha256": v.sha256, "first_seen_at": iso(v.created_at), "content": v.data()}
             for v in export.versions], indent=2, ensure_ascii=False))
    return buffer.getvalue(), summary


def participant_transcripts(researcher, participant, now=None):
    """One participant's conversations in the researcher's study, for their
    own request (GitHub #12): user and assistant messages only, never the
    instructions (study material). The shape is the per-participant JSON
    the transcript report builders read
    (.docs/guides/participant-transcript-reports/DEV_GUIDE.md)."""
    now = time.time() if now is None else now
    windows = {w.id: w for w in ChatWindow.query.filter_by(provider_id=researcher.id, patient_id=participant.id)}
    conversations = (Conversation.query.filter(Conversation.user_id == participant.id,
                                               Conversation.window_id.in_(list(windows)))
                     .order_by(Conversation.created_at, Conversation.id).all() if windows else [])
    templates = {t.id: t for t in ChatTemplate.query.filter(
        ChatTemplate.id.in_({c.template_id for c in conversations if c.template_id}))} if conversations else {}
    dropped = 0
    out = []
    for c in conversations:
        messages = c.messages.order_by(None).order_by(Message.timestamp, Message.id).all()
        kept = [m for m in messages if m.role in ("user", "assistant")]
        dropped += len(messages) - len(kept)
        window = windows.get(c.window_id)
        template = templates.get(c.template_id)
        out.append({
            "conversation_id": c.id,
            "title": c.title,
            "flow_name": window.flow_name if window else None,
            "window_title": window.title if window else None,
            "template_title": template.title if template else None,
            "model": c.model.name if c.model else None,
            "created_at_epoch": c.created_at,
            "created_at_utc": iso(c.created_at),
            "message_count": len(kept),
            "messages": [{"role": m.role, "content": m.content, "timestamp_epoch": m.timestamp,
                          "timestamp_utc": iso(m.timestamp)} for m in kept],
        })
    instance = current_app.config.get("CLOZE_INSTANCE") or "cloze"
    return {
        "export": {
            "participant_id": participant.username,
            "generated_at_utc": iso(now),
            "source_database": f"cloze ({instance})",
            "scope": f"all conversations for participant {participant.username} in this study",
            "content": "user and assistant messages only; instructions excluded",
            "non_user_assistant_messages_excluded": dropped,
            "conversation_count": len(out),
            "total_messages": sum(c["message_count"] for c in out),
        },
        "conversations": out,
    }


README = """Cloze study export
==================
Instance: {instance}. Exported {exported_at} by Cloze {version}. All times are UTC (ISO 8601).

Who is in it
------------
The researcher's own participants. Each appears only by a random id (participant), the same in
every export. Test participants and accounts the team left out of the study's data are listed in
participants.csv, with the reason, but nothing they wrote is in this export (data_exported = false).

Telling pilot data apart
------------------------
Conversations that started on Cloze 0.9.0 or later have an exercise version (version_at_start in
conversations.csv); older ones don't. participants.csv also gives each participant's first
enrolment and first conversation, so the data can be split by date or by person.

Files
-----
participants.csv     One row per participant: in the study, first enrolled, test participant, left
                     out (with reason and when), whether their data is exported, how many
                     conversations, and how many have no exercise version (from before 0.9.0).
enrollments.csv      Each enrolment in each of the study's flows: when, active or withdrawn, when
                     withdrawn.
conversations.csv    Each exported conversation: its group and exercise, when it started, whether the
                     safety information was agreed to, when and why it ended, turns, and the exercise
                     version it started with.
messages.csv         Every message, in order (turn_index from 0), with its text. A participant message
                     has the exercise version its page showed (version_shown); a reply has the model
                     call it came from (generation).
generations.csv      Every model call, one row per attempt (retries included, is_selected marks the
                     one used): outcome (success, refusal, error, timeout, empty, truncated), the
                     provider's finish reason, model requested and served, settings sent, tokens and
                     times. Calls are recorded from Cloze 0.9.0.
generations.jsonl    The same calls, and each participant message, as MindBench generation.v1 rows
                     (one $defs/generation row per line), for conversations that started on 0.9.0 or
                     later. Texts are inline under data_tier "restricted". Fields generation.v1 has
                     no place for yet (HTTP status, request id, retry link, request fingerprint) are
                     under surface_meta.cloze.
requests.jsonl       Each call's request as sent, rebuilt from its record and checked against its
                     fingerprint (request_sha256): {{"key", "raw_request"}}. A request that couldn't be
                     rebuilt has raw_request null and says why.
exercise_versions.csv / .json
                     Each exercise version referred to: everything the exercise showed and set (title,
                     purpose, model, length, greeting, characters, guide, Need help?, safety
                     information, writing animation) and the fingerprint of its instructions without
                     the participant's own sections (their safety plan). The .json has each in full.
study_changes.csv    Changes made in Study Design (exercises, groups, flows, study settings, prompts,
                     characters, guides, media), with before and after values where recorded. Recorded
                     in full from Cloze 0.8.0.
manifest.json        What this export is, and the counts.

What the AI was given
---------------------
A conversation's instructions are fixed when it starts. Each model call records the exact
instructions sent (system_prompt_text in generations.jsonl), the messages sent (by id), any
turn-limit notice, and every setting. From 0.9.0 the AI is sent the whole conversation, leaving out
the oldest messages only past the model's context limit (history_left_out).

Older data
----------
Before 0.9.0 Cloze didn't record model calls or exercise versions. For those conversations the
instructions at the start are known; the model is known, but not the exact identifier sent at the
time. Nothing is filled in from today's settings.
"""
