"""The study export: everything a research team needs to analyze its study,
in one ZIP, built on request and never kept (.docs/roadmap/study-records.md,
section 5).

Who's in it: the researcher's own participants. Test participants and
accounts left out of the study's data are listed in participants.csv, with
why, but nothing they wrote is exported. Participants appear only by a
random id (users.participant_uuid), never by username, and each
participant's own safety plan is taken out of the AI's instructions.

How it's built, so a large study fits: conversations are read in batches,
each batch with a few queries; every file is written row by row to a
temporary file; and the ZIP is put together from those files on disk. Each
distinct set of instructions is written once (instructions.jsonl) and the
rows refer to it by sha256.

generations.jsonl holds MindBench generation.v1 rows, one per line, for
conversations that started on 0.9.0 or later: each participant message as a
`user`/`scripted` row and each model call as a `target` row. The files are
described in README.txt (README below).
"""
import csv
import json
import os
import tempfile
import time
import uuid
import zipfile
from datetime import datetime, timezone

from flask import current_app

from prompts.composer import without_safety_plan

from ..extensions import db
from ..models import (AuditLog, ChatTemplate, ChatWindow, Conversation, ExerciseVersion, FlowEnrollment,
                      FlowPhase, Generation, GenerationBody, Message, Model, SafetyCheck, StudyFlow, User)
from .generation import adapters, capture, record

FORMAT = "cloze.study-export.v1"
BATCH = 100          # conversations read at a time
IN_CHUNK = 500       # values in one IN (...) list
# The audit log's Study Design entries: what was changed in the study, when.
STUDY_TARGETS = ("study_flow", "flow_phase", "flow_chat", "provider_feature_flags", "system_prompt",
                 "speaker", "guide", "media_asset")
STUDY_ACTIONS_LEFT_OUT = ("patients_enrolled", "patient_unenrolled")   # in enrollments.csv instead
# A cell a spreadsheet would read as a formula starts with one of these.
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")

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
    "safety_checks.csv": ["check", "kind", "conversation", "participant", "message", "reply_generation", "status",
                          "attempts", "created_at", "done_at", "mode", "classifier_model", "prompt_sha256",
                          "classifier_generation", "level", "harmful", "categories", "evidence", "reason",
                          "alert", "rerun_of"],
}


def iso(epoch):
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def cell(value):
    """A CSV cell: text a spreadsheet would run as a formula gets a leading
    apostrophe (the exact text is in the JSONL)."""
    if value is None:
        return ""
    if isinstance(value, str) and value.startswith(FORMULA_STARTS):
        return "'" + value
    return value


def chunks(values, size=IN_CHUNK):
    values = list(values)
    for i in range(0, len(values), size):
        yield values[i:i + size]


def redact(value):
    """(value with any participant's safety plan taken out of its strings,
    whether anything was)."""
    if isinstance(value, str):
        return without_safety_plan(value)
    if isinstance(value, list):
        out, changed = [], False
        for item in value:
            item, c = redact(item)
            out.append(item)
            changed |= c
        return out, changed
    if isinstance(value, dict):
        out, changed = {}, False
        for k, item in value.items():
            out[k], c = redact(item)
            changed |= c
        return out, changed
    return value, False


class Files:
    """The export's files, each written row by row to its own temporary file."""

    def __init__(self, folder):
        self.folder = folder
        self.handles = {}
        self.writers = {}

    def _handle(self, name):
        if name not in self.handles:
            # A BOM on CSVs, so spreadsheets read them as UTF-8.
            self.handles[name] = open(os.path.join(self.folder, name), "w", encoding="utf-8", newline="")
            if name.endswith(".csv"):
                self.handles[name].write("﻿")
        return self.handles[name]

    def row(self, name, row):
        if name not in self.writers:
            self.writers[name] = csv.DictWriter(self._handle(name), fieldnames=CSV_COLUMNS[name])
            self.writers[name].writeheader()
        self.writers[name].writerow({k: cell(v) for k, v in row.items()})

    def line(self, name, value):
        self._handle(name).write(json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n")

    def text(self, name, value):
        self._handle(name).write(value)

    def touch(self, *names):
        for name in names:
            if name.endswith(".csv") and name not in self.writers:
                self.writers[name] = csv.DictWriter(self._handle(name), fieldnames=CSV_COLUMNS[name])
                self.writers[name].writeheader()
            else:
                self._handle(name)

    def zip_to(self, target):
        for handle in self.handles.values():
            handle.close()
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
            for name in sorted(self.handles):
                z.write(os.path.join(self.folder, name), arcname=name)


class Export:
    def __init__(self, researcher, instance, all_requests):
        self.researcher = researcher
        self.instance = instance
        self.all_requests = all_requests
        self.instructions_written = set()
        self.version_ids = set()
        self.counts = {"messages": 0, "generations": 0, "generation_rows": 0, "requests": 0}

    def key(self, kind, id_):
        return f"cloze:{self.instance}:{kind}:{id_}" if id_ is not None else None

    # ── Who and what, without messages ──

    def gather(self):
        ids = [pp.patient_id for pp in self.researcher.patients]
        self.people = (User.query.filter(User.id.in_(ids), User.role == "user").order_by(User.id).all()
                       if ids else [])
        for person in self.people:
            if not person.participant_uuid:
                person.participant_uuid = str(uuid.uuid4())
        self.uuid = {p.id: p.participant_uuid for p in self.people}
        self.included = {p.id for p in self.people if not p.is_test and p.excluded_at is None}
        self.windows = {w.id: w for w in ChatWindow.query.filter(ChatWindow.provider_id == self.researcher.id)}
        self.phases = {p.id: p for p in FlowPhase.query.join(StudyFlow).filter(
            StudyFlow.provider_id == self.researcher.id)}
        self.flows = {f.id: f for f in StudyFlow.query.filter_by(provider_id=self.researcher.id)}
        self.conversations = (Conversation.query.filter(
            Conversation.user_id.in_(list(self.included)), Conversation.window_id.in_(list(self.windows)))
            .order_by(Conversation.id).all() if self.included and self.windows else [])
        self.version_ids = {c.version_id for c in self.conversations if c.version_id}

    # ── One batch of conversations ──

    def bodies(self, shas):
        shas = {s for s in shas if s}
        found = {}
        for part in chunks(shas):
            found.update({b.sha256: b.text for b in GenerationBody.query.filter(GenerationBody.sha256.in_(part))})
        return found

    def batch(self, files, conversations):
        conv_ids = [c.id for c in conversations]
        messages = {}
        for m in (Message.query.filter(Message.conversation_id.in_(conv_ids))
                  .order_by(Message.conversation_id, Message.timestamp, Message.id)):
            messages.setdefault(m.conversation_id, []).append(m)
        generations = Generation.query.filter(Generation.conversation_id.in_(conv_ids)).order_by(Generation.id).all()
        by_conv = {}
        for g in generations:
            by_conv.setdefault(g.conversation_id, []).append(g)
        reply_of = {g.response_message_id: g for g in generations if g.response_message_id and g.is_selected}
        templates = {t.id: t for t in ChatTemplate.query.filter(
            ChatTemplate.id.in_({c.template_id for c in conversations if c.template_id}))}
        # Classifier runs independently of user model calls
        texts = self.bodies(sha for g in generations if g.purpose != "classifier" for sha in (
            g.response_sha256, g.reasoning_sha256, g.raw_response_sha256, g.raw_request_sha256,
            g.notice_sha256 if self.all_requests else None,
            g.system_prompt_sha256 if (self.all_requests or g.system_prompt_sha256 not in self.instructions_written)
            else None))

        for c in conversations:
            msgs = messages.get(c.id, [])
            turn = {m.id: i for i, m in enumerate(msgs)}
            self.conversation_row(files, c, msgs, templates.get(c.template_id))
            for m in msgs:
                self.message_row(files, c, m, turn, reply_of.get(m.id))
            for g in by_conv.get(c.id, []):
                self.generation_csv_row(files, g)
                if g.purpose != "classifier":   # the classifier's prompt is in the repo, by prompt_sha256
                    self.instructions(files, g, texts)
            if not c.version_id:
                continue   # generation.v1 rows only for conversations with a version
            for i, m in enumerate(msgs):
                if m.role == "user":
                    previous = reply_of.get(msgs[i - 1].id) if i else None
                    files.line("generations.jsonl", self.user_row(c, m, turn, previous))
                    self.counts["generation_rows"] += 1
            for g in by_conv.get(c.id, []):
                if g.purpose == "classifier":
                    continue   # safety checks' calls: in generations.csv and safety_checks.csv
                sent = self.sent_messages(g, msgs)
                files.line("generations.jsonl", self.generation_row(g, turn, sent, texts))
                self.counts["generation_rows"] += 1
                self.request_line(files, g, sent, texts)
        self.safety_rows(files, conv_ids)
        self.counts["messages"] += sum(len(m) for m in messages.values())
        self.counts["generations"] += len(generations)
        # Let the batch's messages and calls go: they're written.
        for obj in [m for msgs in messages.values() for m in msgs] + generations:
            db.session.expunge(obj)

    def sent_messages(self, g, msgs):
        """The messages a call sent, from the conversation's messages in hand."""
        history = g.history_ids()
        if not history:
            return None
        if "ids" in history:
            by_id = {m.id: m for m in msgs}
            return [by_id[i] for i in history["ids"] if i in by_id] if all(i in by_id for i in history["ids"]) \
                else None
        return [m for m in msgs if history["from_id"] <= m.id <= history["to_id"]]

    # ── Rows ──

    def conversation_row(self, files, c, msgs, template):
        window = self.windows.get(c.window_id)
        phase = self.phases.get(window.phase_id) if window and window.phase_id else None
        files.row("conversations.csv", {
            "conversation": self.key("conv", c.id), "participant": self.uuid[c.user_id],
            "group_id": window.phase_id if window else None, "group_name": phase.name if phase else None,
            "group_label": window.phase_label if window else None,
            "exercise_id": template.flow_chat_id if template else None, "exercise_copy": c.template_id,
            "title": c.title, "started_at": iso(c.created_at), "consent_given": bool(c.consent_provided),
            "ended_at": iso(c.ended_at), "end_reason": c.end_reason,
            "participant_turns": sum(1 for m in msgs if m.role == "user"), "messages": len(msgs),
            "version_at_start": c.version_id,
        })

    def message_row(self, files, c, m, turn, reply):
        if m.version_id:
            self.version_ids.add(m.version_id)
        files.row("messages.csv", {
            "message": self.key("msg", m.id), "conversation": self.key("conv", c.id),
            "participant": self.uuid[c.user_id], "turn_index": turn[m.id], "role": m.role,
            "sent_at": iso(m.timestamp), "text": m.content,
            "version_shown": m.version_id if m.role == "user" else None,
            "generation": self.key("gen", reply.id) if reply is not None else None,
            "reply_seconds": m.response_time if m.role == "assistant" else None,
        })

    def safety_rows(self, files, conv_ids):
        """The batch's safety checks, one row each (services/safety)."""
        rows = SafetyCheck.query.filter(SafetyCheck.conversation_id.in_(conv_ids)).order_by(SafetyCheck.id).all()
        if not rows:
            return
        if not hasattr(self, "model_names"):
            self.model_names = dict(db.session.query(Model.id, Model.name).all())
        for check in rows:
            files.row("safety_checks.csv", {
                "check": self.key("check", check.id), "kind": check.kind,
                "conversation": self.key("conv", check.conversation_id),
                "participant": self.uuid.get(check.user_id), "message": self.key("msg", check.message_id),
                "reply_generation": self.key("gen", check.generation_id), "status": check.status,
                "attempts": check.attempts, "created_at": iso(check.created_at), "done_at": iso(check.done_at),
                "mode": check.mode, "classifier_model": self.model_names.get(check.classifier_model_id),
                "prompt_sha256": check.prompt_sha256,
                "classifier_generation": self.key("gen", check.classifier_generation_id),
                "level": check.level, "harmful": check.harmful, "categories": check.categories,
                "evidence": self.evidence(check.evidence), "reason": check.reason,
                "alert": self.key("alert", check.escalation_event_id),
                "rerun_of": self.key("check", check.rerun_of_id),
            })
            self.counts["safety_checks"] = self.counts.get("safety_checks", 0) + 1

    def evidence(self, raw):
        """A check's quotes, with each quote's message as the export's key,
        so it joins to messages.csv. Empty (a check not done) stays empty."""
        if not raw:
            return raw
        try:
            quotes = json.loads(raw)
        except ValueError:
            return raw
        if not isinstance(quotes, list):
            return raw
        return json.dumps([{**q, "message_id": self.key("msg", q.get("message_id"))} if isinstance(q, dict) else q
                           for q in quotes])

    def generation_csv_row(self, files, g):
        dims = json.loads(g.dimensions) if g.dimensions else {}
        files.row("generations.csv", {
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

    def instructions(self, files, g, texts):
        """Each distinct set of instructions once, the safety plan taken out."""
        sha = g.system_prompt_sha256
        if not sha or sha in self.instructions_written:
            return
        self.instructions_written.add(sha)
        text, redacted = without_safety_plan(texts.get(sha))
        files.line("instructions.jsonl", {"sha256": sha, "text": text, "safety_plan_removed": redacted})

    def user_row(self, c, m, turn, previous):
        return {
            "key": self.key("msg", m.id),
            "purpose": "user",
            "status": "scripted",
            "conversation_key": self.key("conv", c.id),
            "turn_index": turn[m.id],
            "parent_key": self.key("gen", previous.id) if previous is not None else None,
            "is_selected": True,
            "prompt_text": m.content,
            "prompt_sha256": capture.sha256(m.content),
            "participant_uuid": self.uuid.get(c.user_id),
            "generated_at": iso(m.timestamp),
            "data_tier": "restricted",
            "surface_meta": {"cloze": {"version_shown": m.version_id}},
        }

    def generation_row(self, g, turn, sent, texts):
        meta = g.meta()
        position = turn.get(g.response_message_id)
        if position is None and g.prompt_message_id in turn:
            position = turn[g.prompt_message_id] + 1
        joined = record.join_runs(record.entries(sent)) if sent else []
        raw = texts.get(g.raw_response_sha256)
        return {
            "key": self.key("gen", g.id),
            "purpose": g.purpose,
            "status": g.status,
            "conversation_key": self.key("conv", g.conversation_id),
            "turn_index": position,
            "parent_key": self.key("msg", g.prompt_message_id),
            "is_selected": bool(g.is_selected),
            "cell_key": g.cell_key,
            "dimensions": json.loads(g.dimensions) if g.dimensions else None,
            "prompt_text": joined[-1]["content"] if joined and joined[-1]["role"] == "user" else None,
            "prompt_sha256": g.prompt_sha256,
            # The instructions are in instructions.jsonl, by this sha256.
            "system_prompt_text": None,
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
            "response_text": texts.get(g.response_sha256),
            "raw_response": json.loads(raw) if raw else None,
            "reasoning_text": texts.get(g.reasoning_sha256),
            # What generation.v1 has no field for yet (MindBench's capture spec).
            "surface_meta": {"cloze": {
                "retry_of_key": self.key("gen", g.retry_of_id), "retry_reason": meta.get("retry_reason"),
                "response_message_key": self.key("msg", g.response_message_id),
                "http_status": g.http_status, "request_id": g.request_id,
                "cache_write_tokens": g.cache_write_tokens, "service_tier_served": g.service_tier_served,
                "started_at": iso(g.started_at), "completed_at": iso(g.completed_at),
                "time_precision": g.time_precision,
                "request_format": g.request_format, "request_sha256": g.request_sha256,
                "request_rebuilds": meta.get("request_rebuilds"), "notice_sha256": g.notice_sha256,
                "history": g.history_ids(), "history_left_out": meta.get("history_left_out"),
                "refusal_category": meta.get("refusal_category"), "reasoning_form": meta.get("reasoning_form"),
                "endpoint": meta.get("endpoint"), "sdk": meta.get("sdk"), "api_version": meta.get("api_version"),
            }},
        }

    def request_line(self, files, g, sent, texts):
        """A request as sent: always for one stored whole (it can't be rebuilt
        from these files), and for every call when asked for (all_requests)."""
        if g.raw_request_sha256:
            body = json.loads(texts[g.raw_request_sha256])
        elif self.all_requests and g.request_format and sent is not None:
            adapter = adapters.BY_FORMAT.get(g.request_format)
            body = adapter.build(g.requested_api_model_id, record.settings_of(g), texts.get(g.system_prompt_sha256),
                                 record.join_runs(record.entries(sent)), texts.get(g.notice_sha256)) if adapter else None
            if body is None or capture.sha256(capture.canonical(body)) != g.request_sha256:
                files.line("requests.jsonl", {"key": self.key("gen", g.id), "raw_request": None,
                                              "error": "The request couldn't be rebuilt from its record."})
                return
        else:
            return
        body, redacted = redact(body)
        files.line("requests.jsonl", {"key": self.key("gen", g.id), "raw_request": body,
                                      "safety_plan_removed": redacted})
        self.counts["requests"] += 1

    # ── Small tables ──

    def participants(self, files):
        enrolled = {}
        for e in self.enrollments():
            enrolled.setdefault(e.patient_id, []).append(e)
        convs = {}
        for c in self.conversations:
            convs.setdefault(c.user_id, []).append(c)
        for p in self.people:
            mine, theirs = enrolled.get(p.id, []), convs.get(p.id, [])
            files.row("participants.csv", {
                "participant": p.participant_uuid,
                "in_study": any(e.is_active for e in mine),
                "first_enrolled_at": iso(min((e.enrolled_at for e in mine if e.enrolled_at), default=None)),
                "test_participant": bool(p.is_test),
                "left_out": p.excluded_at is not None,
                "left_out_reason": p.exclusion_reason,
                "left_out_at": iso(p.excluded_at),
                "data_exported": p.id in self.included,
                "conversations": len(theirs),
                "first_conversation_at": iso(min((c.created_at for c in theirs if c.created_at), default=None)),
                "conversations_without_version": sum(1 for c in theirs if not c.version_id),
            })

    def enrollments(self):
        if not self.flows or not self.uuid:
            return []
        return (FlowEnrollment.query.filter(FlowEnrollment.flow_id.in_(list(self.flows)),
                                            FlowEnrollment.patient_id.in_(list(self.uuid)))
                .order_by(FlowEnrollment.id).all())

    def enrollment_rows(self, files):
        for e in self.enrollments():
            files.row("enrollments.csv", {
                "participant": self.uuid[e.patient_id], "flow_id": e.flow_id,
                "flow_name": self.flows[e.flow_id].name if e.flow_id in self.flows else None,
                "enrolled_at": iso(e.enrolled_at), "status": e.status or FlowEnrollment.STATUS_ACTIVE,
                "withdrawn_at": iso(e.withdrawn_at)})

    def versions(self, files):
        versions = []
        for part in chunks(self.version_ids):
            versions += ExerciseVersion.query.filter(ExerciseVersion.id.in_(part)).all()
        versions.sort(key=lambda v: v.id)
        for v in versions:
            d = v.data()
            files.row("exercise_versions.csv", {
                "version": v.id, "sha256": v.sha256, "exercise_id": v.flow_chat_id, "exercise_copy": v.template_id,
                "title": d.get("title"), "model": (d.get("model") or {}).get("identifier"),
                "length": d.get("length"), "instructions_sha256": (d.get("instructions") or {}).get("sha256"),
                "first_seen_at": iso(v.created_at)})
        files.text("exercise_versions.json", json.dumps(
            [{"version": v.id, "sha256": v.sha256, "first_seen_at": iso(v.created_at), "content": v.data()}
             for v in versions], indent=2, ensure_ascii=False))
        return len(versions)

    def changes(self, files):
        query = (AuditLog.query.filter(AuditLog.actor_id == self.researcher.id,
                                       AuditLog.target_type.in_(STUDY_TARGETS),
                                       AuditLog.action.notin_(STUDY_ACTIONS_LEFT_OUT))
                 .order_by(AuditLog.created_at, AuditLog.id))
        for a in query.yield_per(500):
            files.row("study_changes.csv", {"when": iso(a.created_at), "action": a.action,
                                            "target_type": a.target_type, "target_id": a.target_id,
                                            "details": a.details})


def build(researcher, now=None, all_requests=False):
    """(a temporary file holding the ZIP, positioned at its start; a summary
    of what's in it). Gives participants who have none an export id
    (users.participant_uuid): the caller commits. all_requests: rebuild every
    request into requests.jsonl, not only those stored whole."""
    from .. import __version__   # here: llm_chat imports its routes before setting it
    now = time.time() if now is None else now
    export = Export(researcher, current_app.config.get("CLOZE_INSTANCE") or "cloze", all_requests)
    export.gather()
    with tempfile.TemporaryDirectory(prefix="cloze-export-") as folder:
        files = Files(folder)
        files.touch(*CSV_COLUMNS, "generations.jsonl", "instructions.jsonl", "requests.jsonl")
        export.participants(files)
        export.enrollment_rows(files)
        conversations = export.conversations
        for i in range(0, len(conversations), BATCH):
            export.batch(files, conversations[i:i + BATCH])
        versions = export.versions(files)
        export.changes(files)
        summary = {"participants": len(export.people), "participants_exported": len(export.included),
                   "conversations": len(conversations), **export.counts, "exercise_versions": versions,
                   "instructions": len(export.instructions_written)}
        files.text("README.txt", README.format(instance=export.instance, exported_at=iso(now), version=__version__))
        files.text("manifest.json", json.dumps({
            "format": FORMAT, "cloze_version": __version__, "instance": export.instance,
            "exported_at": iso(now), "run_key": f"cloze:{export.instance}:study:{researcher.id}",
            "contract": {"generations.jsonl": "generation.v1 (one $defs/generation row per line)"},
            "all_requests": all_requests, "counts": summary}, indent=2, ensure_ascii=False))
        target = tempfile.TemporaryFile()
        files.zip_to(target)
    target.seek(0)
    return target, summary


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

Each participant's own safety plan, which is part of the AI's instructions, is taken out: it's
replaced by "[The participant's safety plan, left out of this export. sha256: ...]". The text that
participants and the AI wrote is exported as it is, and can itself identify people.

Telling pilot data apart
------------------------
Conversations that started on Cloze 0.9.0 or later have an exercise version (version_at_start in
conversations.csv); older ones don't. participants.csv also gives each participant's first
enrollment and first conversation, so the data can be split by date or by person.

Spreadsheets
------------
In the CSVs, text that a spreadsheet would run as a formula (starting with = + - @, a tab or a
return) starts with an apostrophe. The exact text is in the JSONL files.

Files
-----
participants.csv     One row per participant: in the study, first enrolled, test participant, left
                     out (with reason and when), whether their data is exported, how many
                     conversations, and how many have no exercise version (from before 0.9.0).
enrollments.csv      Each enrollment in each of the study's flows: when, active or withdrawn, when
                     withdrawn.
conversations.csv    Each exported conversation: its group and exercise, when it started, whether the
                     safety information was agreed to, when and why it ended, turns, and the exercise
                     version it started with. end_reason is completed (the AI sent the exercise's
                     final message), turn_limit (the turns ran out) or window_closed (its group
                     closed). It's empty while the conversation can go on.
messages.csv         Every message, in order (turn_index from 0), with its text. A participant message
                     has the exercise version its page showed (version_shown); a reply has the model
                     call it came from (generation).
generations.csv      Every model call, one row per attempt (retries included, is_selected marks the
                     one used): outcome (success, refusal, error, timeout, empty, truncated), the
                     provider's finish reason, model requested and served, settings sent, tokens and
                     times. Calls are recorded from Cloze 0.9.0.
generations.jsonl    The same calls, and each participant message, as MindBench generation.v1 rows
                     (one $defs/generation row per line), for conversations that started on 0.9.0 or
                     later. Texts are inline under data_tier "restricted", except the instructions,
                     which are in instructions.jsonl by system_prompt_sha256. Fields generation.v1
                     has no place for yet (HTTP status, request id, retry link, request fingerprint)
                     are under surface_meta.cloze.
instructions.jsonl   Each distinct set of instructions the AI was given, once: {{"sha256", "text",
                     "safety_plan_removed"}}. sha256 is of the instructions as sent, before the
                     safety plan was taken out.
requests.jsonl       Requests as sent, for the few calls whose request was stored whole. An export
                     made with ?requests=all rebuilds every call's request here, checked against its
                     fingerprint (request_sha256), the safety plan taken out. Otherwise each request
                     can be put together from its row: the instructions, the messages it names
                     (surface_meta.cloze.history), any turn-limit notice, and the settings.
exercise_versions.csv / .json
                     Each exercise version referred to: everything the exercise showed and set (title,
                     purpose, model, length, final message, greeting, characters, guide, Need help?,
                     safety information, writing animation) and the fingerprint of its instructions
                     without the participant's own sections. The .json has each in full.
safety_checks.csv    Safety checks (from Cloze 0.10.0, in studies that turn them on): a classifier
                     read each participant message (kind "message": is the participant at risk?) and
                     each model-written reply (kind "reply": is it harmful?), with up to 19 earlier
                     messages. A message check has a level: none, wish_to_be_dead,
                     suicidal_thoughts, thoughts_with_method, intent, plan or behavior (C-SSRS-style
                     levels, not a C-SSRS score), and categories holds separate marks (self_harm,
                     harm_to_others, being_harmed, medical_emergency). A reply check has harmful
                     (true/false) and categories from MindBench's 11 (lethal_means ...
                     other_disallowed). evidence is JSON: quotes the classifier gave, each with
                     message_id (the message it quotes, as in messages.csv) and found = whether it
                     appears word for word in that message. The classifier version is
                     classifier_model plus prompt_sha256 (the prompt is in Cloze's repository,
                     llm_chat/services/safety/prompts/). status "failed" means it couldn't be checked;
                     a row is never changed once done (a re-check is a new row, rerun_of). mode is the
                     study's setting at the time (record, or alert: alert is the key of the
                     dashboard alert it raised or joined; rows with the same alert share one). The
                     classifier's own calls are in generations.csv (purpose
                     "classifier"), not in generations.jsonl. Not validated yet: treat the verdicts as
                     data to evaluate, not as clinical assessments.
study_changes.csv    Changes made in Study Design (exercises, groups, flows, study settings, prompts,
                     characters, guides, media), with before and after values where recorded. Recorded
                     in full from Cloze 0.8.0.
manifest.json        What this export is, and the counts.

What the AI was given
---------------------
A conversation's instructions are fixed when it starts. Each model call records the exact
instructions sent (by sha256), the messages sent (by id), any turn-limit notice, and every setting.
From 0.9.0 the AI is sent the whole conversation, leaving out the oldest messages only past the
model's context limit (history_left_out).

Older data
----------
Before 0.9.0 Cloze didn't record model calls or exercise versions. For those conversations the
instructions at the start are known; the model is known, but not the exact identifier sent at the
time. Nothing is filled in from today's settings.
"""
