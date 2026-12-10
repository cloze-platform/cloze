"""What a participant can see: one place for the rules.

build(user) returns the participant's groups (chat windows) and exercises
(chat templates) with their state, the conversations they can open, and the
study-level state the menu and Home need: the safety plan, saving to the
notebook, reports and opening hours.

The redesigned pages render from it, and today's /api/windows/current and
/api/conversations are built from it too, so the two interfaces can't
disagree about what a participant sees. Change visibility rules here, not in
the routes.

The main rules:
- Hidden windows don't exist for the participant. Withdrawing from a study
  hides the windows that haven't ended, so they disappear too.
- Hidden templates don't exist either.
- An exercise's conversation is the participant's first conversation for that
  window and template.
- An exercise is Finished when its conversation has ended (ended_at; see
  services/conversation_end.py), Started when it has messages, otherwise Not
  started. Reading a conversation whose window has ended records it as ended.
- An exercise that isn't ready, or that the research team has hidden (or
  whose group they've hidden), isn't there until the participant starts it
  (services/readiness.py). A hidden group with nothing started isn't there
  at all. Test participants see what the team has hidden, marked.
"""

import json
import time
from dataclasses import dataclass, field
from functools import cached_property

from flask import current_app
from sqlalchemy import case, func

from ..extensions import db
from ..models import ChatTemplate, ChatWindow, Conversation, Message, Report, SafetyPlan, SavedSelection
from ..models.study_flow import FlowEnrollment, FlowPhase, StudyFlow
from ..utils.settings_resolution import Settings, get_provider_id_for_patient
from ..utils.access_hours import DEFAULT_TZ
from . import readiness, study_features, study_pages, test_participants
from .conversation_end import stamp_window_closed, turn_limit

NOT_STARTED, STARTED, FINISHED = "not_started", "started", "finished"




@dataclass
class Exercise:
    """One chat template in a group, with the participant's conversation if any."""
    template: ChatTemplate
    group: "Group" = field(repr=False)
    conversation: Conversation | None = None
    message_count: int = 0
    turns_used: int = 0
    max_turns: int | None = None
    # Hidden from participants by the research team itself (not only through its
    # group); only set for a test participant.
    hidden_from_participants: bool = False

    @property
    def id(self):
        return self.template.id

    @property
    def title(self):
        return self.template.title

    @property
    def conversation_id(self):
        return self.conversation.id if self.conversation else None

    @property
    def turns_left(self):
        return max(0, self.max_turns - self.turns_used) if self.max_turns else None

    @property
    def end_reason(self):
        """Why a finished exercise ended, or None. The recorded reason when
        there is one (Conversation.end_reason). Otherwise the turn count: a
        conversation already at the limit before reasons were recorded."""
        if self.conversation is None:
            return None
        if self.conversation.ended_at is not None:
            return self.conversation.end_reason
        if self.max_turns and self.turns_used >= self.max_turns:
            return Conversation.TURN_LIMIT
        if self.group.is_closed:
            return Conversation.WINDOW_CLOSED
        return None

    @property
    def state(self):
        if self.end_reason:
            return FINISHED
        return STARTED if self.message_count else NOT_STARTED


@dataclass
class Group:
    """A chat window: the exercises the participant has for one phase or cycle.

    A window made from a study flow's phase reads the phase as it is now, so
    the research team's renames, card lines and reordering reach participants
    already enrolled. `phase` is that phase when the group is named by it: in
    a phased flow, or an always-available flow with more than one group. A
    flow with a single group goes by the flow's name, as it always has.
    """
    window: ChatWindow
    status: str
    exercises: list = field(default_factory=list)
    phase: object = field(default=None, repr=False)
    order: tuple = ()
    # Hidden from participants by the research team; only set for a test participant.
    hidden_from_participants: bool = False

    @property
    def id(self):
        return self.window.id

    @property
    def name(self):
        if self.phase is not None:
            return self.phase.name
        return self.window.phase_label or self.window.flow_name or self.window.title

    @property
    def blurb(self):
        """The line under the group's name on its card, or None."""
        return self.phase.description if self.phase is not None else None

    @property
    def is_open(self):
        return self.status == ChatWindow.OPEN

    @property
    def is_upcoming(self):
        return self.status == ChatWindow.UPCOMING

    @property
    def is_closed(self):
        return self.status in ChatWindow.CLOSED_STATUSES

    @property
    def opens_at(self):
        return self.window.start_date

    @property
    def closes_at(self):
        return self.window.end_date

    def count(self, state):
        return sum(1 for e in self.exercises if e.state == state)


@dataclass
class Chat:
    """A conversation the participant can see, as /api/conversations lists it."""
    conversation: Conversation
    window: ChatWindow | None
    status: str | None
    message_count: int


@dataclass
class SafetyPlanState:
    """The participant's safety plan, as their pages show it.

    state is one of:
      off             the study doesn't use safety plans
      none            the research team hasn't started one yet
      your_turn       a draft is waiting for the participant's sections
      waiting         submitted for the first time, waiting for review
      approved        active, nothing pending
      change_waiting  active, with changes waiting for review
    """
    required: bool
    state: str
    sections_done: int = 0     # of the participant's four sections, in the draft
    SECTIONS = 4

    @property
    def blocks_starting(self):
        """Exercises can't be started until a required plan is approved (the
        server enforces this in start_conversation_from_template)."""
        return self.required and self.state not in ("approved", "change_waiting")


@dataclass
class Nav:
    user: object
    now: float
    provider_id: int | None
    groups: list           # every visible window, oldest first
    chats: list            # every conversation the participant can see, newest first
    max_turns: int | None
    settings: Settings = field(repr=False, default=None)

    # ── Groups and exercises ──

    @property
    def open_groups(self):
        return [g for g in self.groups if g.is_open]

    @property
    def upcoming_groups(self):
        return sorted((g for g in self.groups if g.is_upcoming), key=lambda g: (g.opens_at, g.id))

    @property
    def menu_groups(self):
        """Groups for the menu and Home, in the research team's order: each
        study flow's groups in the order the team set, flows in the order the
        participant joined them, then chat windows made by hand by when they
        open."""
        return sorted(self.groups, key=lambda g: g.order)

    @property
    def exercises(self):
        return [e for g in self.groups for e in g.exercises]

    def exercise_for_template(self, template_id):
        return next((e for e in self.exercises if e.id == template_id), None)

    def exercise_for_conversation(self, conversation_id):
        return next((e for e in self.exercises if e.conversation_id == conversation_id), None)

    def focus_group(self, current_exercise=None):
        """The group to open in the menu: the one holding the current exercise;
        otherwise the open group with the most recently used exercise in
        progress; otherwise the first open group with anything left to do."""
        if current_exercise:
            return next((g for g in self.groups if any(e.id == current_exercise for e in g.exercises)), None)
        started = [e for g in self.open_groups for e in g.exercises if e.state == STARTED]
        if started:
            return max(started, key=lambda e: (e.conversation.updated_at or 0, e.conversation.id)).group
        return next((g for g in self.menu_groups
                     if g.is_open and any(e.state != FINISHED for e in g.exercises)), None)

    def locked(self, exercise):
        """Why the participant can't start this exercise now, or None."""
        if exercise.conversation is not None:
            return None
        if not exercise.group.is_open:
            return "window"
        if self.safety_plan.blocks_starting:
            return "safety_plan"
        return None

    # ── Study-level state (loaded when first used) ──

    @cached_property
    def safety_plan(self):
        return safety_plan_state(self.user.id, self.provider_id, self.settings,
                                 test=self.user.is_test_participant)

    @cached_property
    def can_save(self):
        return study_features.enabled(study_features.NOTEBOOK, self.settings)

    @cached_property
    def videos_allowed(self):
        return study_features.videos_allowed(self.settings)

    @cached_property
    def notebook_count(self):
        return SavedSelection.query.filter_by(user_id=self.user.id).count()

    @cached_property
    def reports_enabled(self):
        return bool(self.settings.get("enable_nlp_report", True))

    @cached_property
    def report_count(self):
        return participant_reports_query(self.user.id).count() if self.reports_enabled else 0

    @cached_property
    def preparing_reports(self):
        """Closed groups whose report is still being made: the participant took
        part, and no report exists yet."""
        if not self.reports_enabled:
            return []
        done = {wid for (wid,) in participant_reports_query(self.user.id).with_entities(Report.window_id)}
        return [g for g in self.groups
                if g.status == "generating_report" and g.id not in done
                and any(e.conversation for e in g.exercises)]

    @cached_property
    def opening_hours(self):
        return opening_hours(self.provider_id, self.settings)

    @cached_property
    def active_plan(self):
        """The approved safety plan, if any: Get help now shows its care team."""
        return SafetyPlan.get_active_plan(self.user.id)

    @cached_property
    def help_content(self):
        """What Get help now adds to the crisis lines: the approved plan's care
        team and first coping strategy, as plain text. Never raises: plan data
        of the wrong shape is left out, so it can't take the help page down."""
        try:
            return help_content(self.active_plan)
        except Exception:
            current_app.logger.exception("Get help now: couldn't read the safety plan")
            return {"care_team": [], "coping": None}

    @cached_property
    def study_pages(self):
        """The study's pages, for Home and the menu, in the team's order
        (services/study_pages.py). A test participant gets hidden ones too."""
        return study_pages.pages_for(self.provider_id, test=self.user.is_test_participant)

    @cached_property
    def study_message(self):
        """The Markdown at the top of Home, or None. Only the study's own
        message: an admin-wide value never shows."""
        return self.settings.study_value("study_message") or None

    @cached_property
    def timezone(self):
        """The study's timezone, for dates on the participant's pages."""
        return self.settings.get("access_hours_timezone", DEFAULT_TZ)


def build(user, now=None):
    """Everything a participant's pages show about their study, as of now."""
    now = time.time() if now is None else now
    provider_id = get_provider_id_for_patient(user.id) if user.is_patient() else None
    # A test participant has the whole study as it's saved now.
    if user.is_test_participant and test_participants.sync(user, provider_id, now):
        db.session.commit()
    settings = Settings(provider_id)
    max_turns = settings.get("max_turns_per_conversation") if user.is_patient() else None

    windows = (ChatWindow.query.filter_by(patient_id=user.id, visible=True)
               .order_by(ChatWindow.id).all())
    conversations = user.conversations.order_by(Conversation.updated_at.desc()).all()

    # Every conversation's window, hidden ones included. A conversation whose
    # window has ended is recorded as finished the first time it's seen.
    windows_by_id = {w.id: w for w in windows}
    missing = {c.window_id for c in conversations if c.window_id and c.window_id not in windows_by_id}
    if missing:
        windows_by_id.update({w.id: w for w in ChatWindow.query.filter(ChatWindow.id.in_(missing))})
    if [c for c in conversations if stamp_window_closed(c, windows_by_id.get(c.window_id), now)]:
        db.session.commit()

    templates = (ChatTemplate.query
                 .filter(ChatTemplate.window_id.in_([w.id for w in windows]), ChatTemplate.visible.is_(True))
                 .order_by(ChatTemplate.window_id, ChatTemplate.order_index, ChatTemplate.id).all()
                 if windows else [])
    counts = _message_counts([c.id for c in conversations])

    # An exercise's conversation: the first one for its window and template
    # that wasn't started over.
    by_exercise = {}
    for c in sorted(conversations, key=lambda c: c.id):
        if c.window_id and c.template_id and c.end_reason != Conversation.RESTARTED:
            by_exercise.setdefault((c.window_id, c.template_id), c)
    # An exercise that isn't ready is hidden until it's started (services/readiness.py).
    allowed = {}
    templates = [t for t in templates
                 if (t.window_id, t.id) in by_exercise or not _not_ready(t, windows_by_id, allowed)]

    layout = _flow_layout(user.id, windows, provider_id)
    # What the research team has hidden: a test participant sees it, marked;
    # anyone else only the exercises they've started, and a hidden group
    # with none of those isn't there.
    test = user.is_test_participant
    hidden_groups = {w.id for w in windows if readiness.group_hidden(w, layout.phases)}
    hidden = {t.id for t in templates if readiness.hidden_by_team(t, layout.phases)}
    # Marked for a test participant: the group, and exercises hidden themselves.
    marked = {t.id for t in templates if t.flow_chat is not None and t.flow_chat.hidden}
    if not test:
        templates = [t for t in templates if t.id not in hidden or (t.window_id, t.id) in by_exercise]
        kept = {t.window_id for t in templates}
        windows = [w for w in windows if w.id not in hidden_groups or w.id in kept]

    groups = {w.id: Group(window=w, status=w.compute_status(now), hidden_from_participants=test and w.id in hidden_groups,
                          **_group_placement(w, layout))
              for w in windows}
    for t in templates:
        group = groups[t.window_id]
        conv = by_exercise.get((t.window_id, t.id))
        total, user_turns = counts.get(conv.id, (0, 0)) if conv else (0, 0)
        group.exercises.append(Exercise(template=t, group=group, conversation=conv, message_count=total,
                                        turns_used=user_turns,
                                        max_turns=turn_limit(t, provider_id, max_turns) if user.is_patient() else None,
                                        hidden_from_participants=test and t.id in marked))

    return Nav(user=user, now=now, provider_id=provider_id, groups=list(groups.values()),
               chats=_visible_chats(conversations, windows_by_id, counts, now), max_turns=max_turns,
               settings=settings)


@dataclass
class _FlowLayout:
    flows: dict        # flow id: StudyFlow
    phases: dict       # phase id: FlowPhase
    phase_counts: dict  # flow id: how many phases it has
    joined: dict       # flow id: when the participant enrolled


def _flow_layout(user_id, windows, provider_id):
    """The study flows and phases behind these windows, in three queries.
    Only the participant's own researcher's flows count, as with greetings,
    casts and guides: a window from another researcher's flow keeps the
    labels it was made with."""
    flow_ids = {w.flow_id for w in windows if w.flow_id}
    if not flow_ids or provider_id is None:
        return _FlowLayout({}, {}, {}, {})
    flows = {f.id: f for f in StudyFlow.query.filter(StudyFlow.id.in_(flow_ids),
                                                     StudyFlow.provider_id == provider_id)}
    flow_ids = set(flows)
    if not flow_ids:
        return _FlowLayout({}, {}, {}, {})
    phases = {p.id: p for p in FlowPhase.query.filter(FlowPhase.flow_id.in_(flow_ids))}
    counts = {}
    for p in phases.values():
        counts[p.flow_id] = counts.get(p.flow_id, 0) + 1
    joined = {e.flow_id: e.enrolled_at for e in
              FlowEnrollment.query.filter(FlowEnrollment.patient_id == user_id,
                                          FlowEnrollment.flow_id.in_(flow_ids))}
    return _FlowLayout(flows, phases, counts, joined)


def _group_placement(window, layout):
    """The phase a window's group is named by (or None), and its place in the
    menu. Flow groups come first: flows by when the participant joined, then
    each flow's groups in the team's order, then by date (a recurring flow's
    cycles). Hand-made windows follow, by when they open."""
    start = window.start_date or 0
    flow = layout.flows.get(window.flow_id)
    if flow is None:
        return {"phase": None, "order": (1, start, 0, 0, start, window.id)}
    phase = layout.phases.get(window.phase_id)
    if phase is not None and phase.flow_id != flow.id:
        phase = None
    named_by_phase = phase is not None and (
        flow.flow_type == "phased"
        or (flow.flow_type == "always" and layout.phase_counts.get(flow.id, 0) > 1))
    joined = layout.joined.get(flow.id) or start
    rank = (phase.order_index or 0) if phase is not None and flow.flow_type != "recurring" else 0
    return {"phase": phase if named_by_phase else None,
            "order": (0, joined, flow.id, rank, start, window.id)}


def _message_counts(conversation_ids):
    """{conversation_id: (messages, participant messages)}."""
    if not conversation_ids:
        return {}
    rows = (db.session.query(Message.conversation_id, func.count(Message.id),
                             func.sum(case((Message.role == "user", 1), else_=0)))
            .filter(Message.conversation_id.in_(conversation_ids))
            .group_by(Message.conversation_id).all())
    return {cid: (total, int(user_turns or 0)) for cid, total, user_turns in rows}


def _not_ready(template, windows, allowed):
    """readiness.hidden_from_participants, reading each researcher's allowed
    models once (allowed caches them by researcher)."""
    provider_id = windows[template.window_id].provider_id
    if provider_id not in allowed:
        allowed[provider_id] = readiness.allowed_model_ids(provider_id)
    return readiness.hidden_from_participants(template, provider_id, allowed[provider_id])


def _visible_chats(conversations, windows, counts, now):
    """The participant's conversations, minus those in hidden windows and
    hidden ones with no messages. A conversation whose window was deleted
    keeps showing, without window details."""
    chats = []
    for c in conversations:
        window = windows.get(c.window_id)
        if window is not None and not window.visible:
            continue
        total = counts.get(c.id, (0, 0))[0]
        if total == 0 and not c.visible:
            continue
        chats.append(Chat(conversation=c, window=window, status=window.compute_status(now) if window else None,
                          message_count=total))
    return chats


def safety_plan_state(patient_id, provider_id, settings=None, test=False):
    """A test participant sees the plan as participants do, but isn't held up
    by it (services/test_participants.py)."""
    settings = settings or Settings(provider_id)
    if not study_features.enabled(study_features.SAFETY_PLAN, settings):
        return SafetyPlanState(required=False, state="off")
    active_plan, pending_plan, draft_plan = SafetyPlan.current(patient_id)   # one rule (#25)
    active, pending, draft = active_plan is not None, pending_plan is not None, draft_plan is not None
    sections_done = sum(1 for section in (draft_plan.get_warning_signs(), draft_plan.get_coping_strategies(),
                                          draft_plan.get_support_network(), draft_plan.get_reasons_for_living())
                        if section) if draft_plan else 0
    if not (active or pending or draft):
        state = "none"
    elif draft and not active:
        state = "your_turn"
    elif active:
        state = "change_waiting" if pending else "approved"
    else:
        state = "waiting"
    return SafetyPlanState(required=not test, state=state, sections_done=sections_done)


def notebook_entries(user_id, limit=50, conversation_id=None):
    """The participant's saved lines, newest first, each with the title of the
    conversation it came from: [(SavedSelection, title)]. limit=None for all;
    conversation_id for one conversation's lines."""
    query = SavedSelection.query.filter_by(user_id=user_id)
    if conversation_id is not None:
        query = query.filter_by(conversation_id=conversation_id)
    query = query.order_by(SavedSelection.created_at.desc(), SavedSelection.id.desc())
    selections = (query.limit(limit) if limit else query).all()
    ids = {s.conversation_id for s in selections}
    titles = dict(db.session.query(Conversation.id, Conversation.title).filter(Conversation.id.in_(ids)).all()) if ids else {}
    return [(s, titles.get(s.conversation_id) or "An exercise") for s in selections]


def help_content(plan):
    """{"care_team": [{name, role, contact_protocol, after_hours}], "coping": str or None}
    from a safety plan, keeping only entries of the expected shape."""
    def text(value):
        return value.strip() if isinstance(value, str) else ""

    if plan is None:
        return {"care_team": [], "coping": None}
    team = plan.get_care_team()
    team = team if isinstance(team, list) else []
    care_team = [{key: text(m.get(key)) for key in ("name", "role", "contact_protocol", "after_hours")}
                 for m in team if isinstance(m, dict) and text(m.get("name"))]
    coping = None
    strategies = plan.get_coping_strategies()
    for item in strategies if isinstance(strategies, list) else []:
        if isinstance(item, dict) and text(item.get("strategy")):
            coping = text(item.get("patient_language")) or text(item.get("strategy"))
            break
    return {"care_team": care_team, "coping": coping}


def participant_reports_query(patient_id):
    """The participant's own reports from visible windows, newest first. One
    per window: the summary report, not the detailed one."""
    return (Report.query.join(ChatWindow)
            .filter(Report.patient_id == patient_id, ChatWindow.visible.is_(True),
                    Report.report_type.in_(("summary", "default")))
            .order_by(Report.generated_at.desc()))


LOCK, READ_ONLY = "lock", "read_only"


def opening_hours(provider_id, settings=None):
    """The study's opening hours now: {"enabled": False}, or enabled with
    open, schedule, reopen and reopens_at (see utils.access_hours.window_status)
    and mode: lock or read_only (ProviderFeatureFlags.access_hours_mode)."""
    settings = settings or Settings(provider_id)
    if not settings.get("access_hours_enabled", False):
        return {"enabled": False}
    start = settings.get("access_hours_start")
    end = settings.get("access_hours_end")
    if not start or not end:
        return {"enabled": False}
    tz = settings.get("access_hours_timezone", DEFAULT_TZ)
    days_raw = settings.get("access_hours_days")
    try:
        days = json.loads(days_raw) if days_raw else None
    except (TypeError, ValueError):
        days = None

    from ..utils.access_hours import window_status
    status = window_status(start, end, tz, days)
    status["enabled"] = True
    mode = settings.get("access_hours_mode", LOCK)
    status["mode"] = READ_ONLY if mode == READ_ONLY else LOCK
    return status


def locked_out(hours):
    """Closed, with the study set to show the resting screen instead of the site."""
    return bool(hours.get("enabled") and not hours.get("open") and hours.get("mode") == LOCK)
