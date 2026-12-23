"""Idempotent schema migration script.

Run this AFTER pulling new code but BEFORE starting the app.
It safely adds missing tables and columns without touching existing data.

Usage:
    python migrate_schema.py              # dry-run (shows what would change)
    python migrate_schema.py --apply      # apply changes

Works with both SQLite and PostgreSQL. On PostgreSQL each change runs in its
own short transaction with a lock timeout, so a running app is never held up
for long; a change that can't get its lock is tried again, then the script
stops and can simply be run again. Indexes are built CONCURRENTLY.
"""

import os
import sys
import sqlite3
import time
from pathlib import Path
from dotenv import load_dotenv

# Load .env from project root
project_root = Path(__file__).parent
load_dotenv(project_root / '.env')

DATABASE_URL = os.environ.get('DATABASE_URL', 'sqlite:///llm_chat.db')


# ── Column additions to existing tables ──────────────────────────
# Format: (table_name, column_name, column_sql)
COLUMN_ADDITIONS = [
    ('system_prompts', 'domain_prompt_id', 'VARCHAR(50)'),
    ('users', 'created_by', 'INTEGER'),
    ('users', 'failed_login_attempts', 'INTEGER DEFAULT 0'),
    ('users', 'locked_until', 'DOUBLE PRECISION'),
    ('provider_feature_flags', 'allowed_prompts', 'TEXT'),
    ('chat_windows', 'flow_name', 'VARCHAR(200)'),
    ('chat_windows', 'phase_label', 'VARCHAR(200)'),
    ('provider_feature_flags', 'is_clinical_use', 'BOOLEAN'),
    ('provider_feature_flags', 'monitoring_disclosure', 'TEXT'),
    ('provider_feature_flags', 'persona_override', 'TEXT'),
    # CLOZE-Guard v0
    ('provider_feature_flags', 'guard_enabled', 'BOOLEAN'),
    ('provider_feature_flags', 'guard_keywords', 'TEXT'),
    ('provider_feature_flags', 'guard_notify_email', 'TEXT'),
    ('provider_feature_flags', 'access_hours_enabled', 'BOOLEAN'),
    ('provider_feature_flags', 'access_hours_start', 'VARCHAR(5)'),
    ('provider_feature_flags', 'access_hours_end', 'VARCHAR(5)'),
    ('provider_feature_flags', 'access_hours_timezone', 'VARCHAR(64)'),
    ('provider_feature_flags', 'access_hours_days', 'TEXT'),
    # Report system v2: FK linkage window→flow (legacy rows stay NULL; the
    # scope resolver falls back to flow_name matching for them)
    ('chat_windows', 'flow_id', 'INTEGER'),
    # Enrollment lifecycle: withdrawal is a soft delete so historical data and
    # the report-v2 'enrollment' scope stay resolvable. Existing rows get
    # status NULL, which the model reads as active (see FlowEnrollment).
    ('flow_enrollments', 'status', 'VARCHAR(20)'),
    ('flow_enrollments', 'withdrawn_at', 'DOUBLE PRECISION'),
    # FK linkage window→phase, for backfilling chats into already-generated
    # windows on always-available flows.
    ('chat_windows', 'phase_id', 'INTEGER'),
    # Link from a participant's chat to the study-design chat it came from
    # (filled in for existing chats after the tables are updated; see below).
    ('chat_templates', 'flow_chat_id', 'INTEGER'),
    # Saved prompts: hidden (shown again later) or deleted, with who and when.
    # Times are DOUBLE PRECISION: on Postgres, REAL keeps only ~7 digits (a
    # timestamp to the nearest ~100 seconds).
    ('system_prompts', 'hidden_at', 'DOUBLE PRECISION'),
    ('system_prompts', 'hidden_by', 'INTEGER'),
    ('system_prompts', 'deleted_at', 'DOUBLE PRECISION'),
    ('system_prompts', 'deleted_by', 'INTEGER'),
    # Chat greeting: researcher default and per-chat override.
    ('provider_feature_flags', 'greeting_text', 'TEXT'),
    ('provider_feature_flags', 'writing_indicator', 'VARCHAR(16)'),
    ('provider_feature_flags', 'greeting_asset_id', 'INTEGER'),
    ('flow_chats', 'greeting_text', 'TEXT'),
    ('flow_chats', 'greeting_asset_id', 'INTEGER'),
    # Why a conversation ended (turn_limit, window_closed, ...). Conversations
    # in windows that have already ended are marked after the update; see below.
    ('conversations', 'ended_at', 'DOUBLE PRECISION'),
    ('conversations', 'end_reason', 'VARCHAR(32)'),
    # The page's id for a participant message, for retried sends (unique per
    # conversation; see INDEX_ADDITIONS).
    ('messages', 'client_message_id', 'VARCHAR(64)'),
    # Closed hours on the new participant pages: 'lock' (NULL) or 'read_only'.
    ('provider_feature_flags', 'access_hours_mode', 'VARCHAR(16)'),
    # Stage 2 groups: the line under a group's name on the participant's Home.
    ('flow_phases', 'description', 'TEXT'),
    # Stage 2 speakers: a chat's cast (JSON list of speaker ids) and main
    # speaker, and who said a saved line. The speakers table itself is new.
    ('flow_chats', 'speaker_ids', 'TEXT'),
    ('flow_chats', 'main_speaker_id', 'INTEGER'),
    ('saved_selections', 'speaker_name', 'VARCHAR(40)'),
    # Stage 2 guides: a chat's guide, whether it opens at the start, and
    # whether the model is given its text. The guides table itself is new.
    ('flow_chats', 'guide_id', 'INTEGER'),
    ('flow_chats', 'guide_opens_on_start', 'BOOLEAN'),
    ('flow_chats', 'guide_to_model', 'BOOLEAN'),
    # Stage 2 Need help?: the researcher's default, and each chat's mode and own content.
    ('provider_feature_flags', 'need_help', 'TEXT'),
    ('flow_chats', 'need_help_mode', 'VARCHAR(10)'),
    ('flow_chats', 'need_help', 'TEXT'),
    # 0.10.0 study pages: the message at the top of Home (study_pages is a new table).
    ('provider_feature_flags', 'study_message', 'TEXT'),
    # Test participants: kept current with Study Design, kept out of the data.
    ('users', 'is_test', 'BOOLEAN'),
    # Groups and exercises the research team has hidden from participants.
    ('flow_phases', 'hidden', 'BOOLEAN'),
    ('flow_chats', 'hidden', 'BOOLEAN'),
    # 0.9.0 (generations is new in 0.9.0; this covers a database that ran
    # an earlier 0.9 build's migration).
    ('generations', 'notice_sha256', 'VARCHAR(64)'),
    # Exercise versions: what a conversation started with, what each
    # participant message's page showed.
    ('conversations', 'version_id', 'INTEGER'),
    ('messages', 'version_id', 'INTEGER'),
    # Leaving an account out of the study's data, and its export id.
    ('users', 'excluded_at', 'DOUBLE PRECISION'),
    ('users', 'excluded_by', 'INTEGER'),
    ('users', 'exclusion_reason', 'TEXT'),
    ('users', 'participant_uuid', 'VARCHAR(36)'),
    # 0.10.0: safety checks (safety_checks and worker_heartbeats are new tables).
    ('provider_feature_flags', 'safety_checks', 'VARCHAR(16)'),
    ('provider_feature_flags', 'safety_alert_level', 'VARCHAR(32)'),
    # Each study turns its Notebook on or off, within the admin's switch.
    ('provider_feature_flags', 'notebook_enabled', 'BOOLEAN'),
    # Words from an exercise's final message, which end its conversations.
    ('flow_chats', 'final_phrase', 'TEXT'),
]

# ── Column types changed in place ────────────────────────────────
# Times added as REAL keep only about 7 digits on PostgreSQL: about 100
# seconds, these days. They become DOUBLE PRECISION, like every other time.
# (On SQLite, REAL is already double precision.) Values stored before keep
# the precision they had.
TYPE_CHANGES = [
    ('users', 'locked_until', 'DOUBLE PRECISION'),
    ('flow_enrollments', 'withdrawn_at', 'DOUBLE PRECISION'),
    ('conversations', 'ended_at', 'DOUBLE PRECISION'),
]

# How long a change waits for its lock on PostgreSQL before giving way to the
# app, and how many times it's tried.
LOCK_TIMEOUT = '5s'
LOCK_TRIES = 5

# ── Indexes on existing tables ───────────────────────────────────
# Format: (index_name, table_name, columns, unique). Created after the columns.
INDEX_ADDITIONS = [
    ('uq_messages_conversation_client', 'messages', 'conversation_id, client_message_id', True),
    # A participant's export id is theirs alone.
    ('uq_users_participant_uuid', 'users', 'participant_uuid', True),
]


def get_sqlite_path():
    """Resolve the SQLite file path from DATABASE_URL."""
    if DATABASE_URL.startswith('sqlite:///'):
        db_path = DATABASE_URL.replace('sqlite:///', '')
        if not os.path.isabs(db_path):
            # Relative paths are relative to the instance/ directory
            db_path = os.path.join(project_root, 'instance', db_path)
        return db_path
    return None


def get_connection():
    """Get a database connection."""
    sqlite_path = get_sqlite_path()
    if sqlite_path:
        if not os.path.exists(sqlite_path):
            print(f"ERROR: Database file not found at {sqlite_path}")
            sys.exit(1)
        return sqlite3.connect(sqlite_path), 'sqlite'
    else:
        try:
            import psycopg2
            conn = psycopg2.connect(DATABASE_URL)
            conn.autocommit = False
            return conn, 'postgresql'
        except ImportError:
            print("ERROR: psycopg2 not installed. Install it for PostgreSQL support.")
            sys.exit(1)


def table_exists(cursor, table_name, db_type):
    if db_type == 'sqlite':
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,)
        )
    else:
        cursor.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema='public' AND table_name=%s",
            (table_name,)
        )
    return cursor.fetchone() is not None


def column_exists(cursor, table_name, column_name, db_type):
    if db_type == 'sqlite':
        cursor.execute(f"PRAGMA table_info({table_name})")
        columns = [row[1] for row in cursor.fetchall()]
        return column_name in columns
    else:
        cursor.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name=%s AND column_name=%s",
            (table_name, column_name)
        )
        return cursor.fetchone() is not None


def index_state(cursor, index_name, db_type):
    """'valid', 'invalid' (a CONCURRENTLY build that didn't finish) or None."""
    if db_type == 'sqlite':
        cursor.execute("SELECT name FROM sqlite_master WHERE type='index' AND name=?", (index_name,))
        return 'valid' if cursor.fetchone() is not None else None
    cursor.execute("SELECT i.indisvalid FROM pg_class c JOIN pg_index i ON i.indexrelid = c.oid "
                   "JOIN pg_namespace n ON n.oid = c.relnamespace "
                   "WHERE n.nspname = 'public' AND c.relname = %s", (index_name,))
    row = cursor.fetchone()
    return None if row is None else ('valid' if row[0] else 'invalid')


def column_type(cursor, table_name, column_name):
    """A PostgreSQL column's data type, or None."""
    cursor.execute("SELECT data_type FROM information_schema.columns "
                   "WHERE table_schema='public' AND table_name=%s AND column_name=%s", (table_name, column_name))
    row = cursor.fetchone()
    return row[0] if row else None


def apply_postgres(conn, cursor, changes):
    """Each change on its own, with a short lock timeout. A change that
    can't get its lock gives way to the app and is tried again; one that
    still can't stops the script, with every earlier change kept."""
    import psycopg2.errors
    conn.rollback()            # end the checks' read-only transaction first
    conn.autocommit = True     # each statement is its own transaction; CONCURRENTLY needs this
    cursor.execute(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
    for sql in changes:
        for attempt in range(1, LOCK_TRIES + 1):
            print(f"  Executing: {sql}")
            try:
                cursor.execute(sql)
                break
            except psycopg2.errors.LockNotAvailable:
                if attempt == LOCK_TRIES:
                    sys.exit(f"Couldn't get the lock for: {sql}\n"
                             "The changes before it are applied. Run the script again, ideally when "
                             "the app is quieter.")
                print(f"    Waiting for the app: lock not free (try {attempt} of {LOCK_TRIES})")
                time.sleep(2 * attempt)


def run_migration(apply=False):
    conn, db_type = get_connection()
    cursor = conn.cursor()
    changes = []

    print(f"Database: {db_type}")
    if db_type == 'sqlite':
        print(f"Path: {get_sqlite_path()}")
    print()

    # ── Check column additions on existing tables ────────────
    for table_name, col_name, col_type in COLUMN_ADDITIONS:
        if not table_exists(cursor, table_name, db_type):
            print(f"  SKIP  {table_name}.{col_name} — table doesn't exist yet (db.create_all will handle it)")
            continue
        if column_exists(cursor, table_name, col_name, db_type):
            print(f"  OK    {table_name}.{col_name} — already exists")
        else:
            sql = f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_type}"
            changes.append(sql)
            print(f"  ADD   {table_name}.{col_name} ({col_type})")

    # ── Check column types (PostgreSQL only) ──
    if db_type == 'postgresql':
        known = {(t, c) for t, c, _ in TYPE_CHANGES}
        for table_name, col_name, col_type in TYPE_CHANGES:
            current = column_type(cursor, table_name, col_name)
            if current == 'real':
                changes.append(f"ALTER TABLE {table_name} ALTER COLUMN {col_name} TYPE {col_type}")
                print(f"  TYPE  {table_name}.{col_name}: real -> {col_type.lower()}")
            elif current is not None:
                print(f"  OK    {table_name}.{col_name} — {current}")
        cursor.execute("SELECT table_name, column_name FROM information_schema.columns "
                       "WHERE table_schema='public' AND data_type='real'")
        for table_name, col_name in cursor.fetchall():
            if (table_name, col_name) not in known:
                print(f"  NOTE  {table_name}.{col_name} is real (7 digits); not changed by this script")

    # ── Check index additions (after the columns they cover) ──
    concurrently = ' CONCURRENTLY' if db_type == 'postgresql' else ''
    for index_name, table_name, columns, unique in INDEX_ADDITIONS:
        if not table_exists(cursor, table_name, db_type):
            continue
        state = index_state(cursor, index_name, db_type)
        if state == 'valid':
            print(f"  OK    index {index_name} — already exists")
            continue
        if state == 'invalid':   # an earlier CONCURRENTLY build that didn't finish
            changes.append(f"DROP INDEX{concurrently} {index_name}")
            print(f"  REDO  index {index_name} — an earlier build didn't finish")
        changes.append(f"CREATE {'UNIQUE ' if unique else ''}INDEX{concurrently} {index_name} "
                       f"ON {table_name} ({columns})")
        print(f"  ADD   index {index_name} on {table_name} ({columns})")

    # ── Check for new tables (will be created by db.create_all) ──
    new_tables = ['safety_plans', 'audit_log', 'escalation_events', 'provider_feature_flags',
                   'study_flows', 'flow_phases', 'flow_chats', 'flow_enrollments', 'study_pages',
                   'media_assets', 'media_renditions', 'speakers', 'guides',
                   'generations', 'generation_bodies', 'exercise_versions',
                   'safety_checks', 'worker_heartbeats']
    print()
    for t in new_tables:
        if table_exists(cursor, t, db_type):
            print(f"  OK    table '{t}' — already exists")
        else:
            print(f"  NEW   table '{t}' — will be created by --apply")

    # ── Conversations in windows that have already ended ─────
    # (marked window_closed by --apply, after the columns exist)
    if table_exists(cursor, 'conversations', db_type) and table_exists(cursor, 'chat_windows', db_type):
        ended_filter = ("c.ended_at IS NULL AND " if column_exists(cursor, 'conversations', 'ended_at', db_type)
                        else "")
        cursor.execute(
            "SELECT COUNT(*) FROM conversations c JOIN chat_windows w ON c.window_id = w.id "
            f"WHERE {ended_filter}(w.end_date < {time.time()} "
            "OR w.status IN ('generating_report', 'report_ready'))"  # ChatWindow.CLOSED_STATUSES
        )
        print(f"\n  {cursor.fetchone()[0]} conversation(s) in ended windows to mark as finished (window_closed)")

    # ── Saved prompts already turned off (marked deleted by --apply) ──
    if table_exists(cursor, 'system_prompts', db_type):
        marked_filter = (" AND deleted_at IS NULL AND hidden_at IS NULL"
                         if column_exists(cursor, 'system_prompts', 'deleted_at', db_type) else "")
        cursor.execute(f"SELECT COUNT(*) FROM system_prompts WHERE NOT visible{marked_filter}")
        print(f"  {cursor.fetchone()[0]} saved prompt(s) already turned off, to mark as deleted")

    # ── Apply or report ──────────────────────────────────────
    print()
    if not changes:
        print("No ALTER TABLE changes needed. All existing tables are up to date.")
        print("New tables (if any) are created by --apply.")
    elif not apply:
        print(f"{len(changes)} change(s) needed. Run with --apply to execute:")
        for sql in changes:
            print(f"  {sql}")
    else:
        print(f"Applying {len(changes)} change(s)...")
        if db_type == 'postgresql':
            apply_postgres(conn, cursor, changes)
        else:
            for sql in changes:
                print(f"  Executing: {sql}")
                cursor.execute(sql)
            conn.commit()
        print("Done. All changes applied successfully.")

    cursor.close()
    conn.close()

    # ── Create any missing tables via SQLAlchemy ────────────
    if apply:
        print("\nRunning db.create_all() for any new tables...")
        try:
            from llm_chat import create_app
            from llm_chat.extensions import db
            # Not the app's report scheduler: no thread querying the
            # database while it's being changed.
            from llm_chat.services.report_scheduler import report_scheduler
            report_scheduler.start = lambda *args, **kwargs: None
            app = create_app()
            with app.app_context():
                db.create_all()
            print("Done. All tables up to date.")
        except Exception as e:
            sys.exit(f"db.create_all() failed: {e}")

        # Participants' chats generated before chat_templates.flow_chat_id
        # existed: link them to the study-design chat they came from.
        print("\nLinking existing chats to their study-design chats...")
        try:
            from llm_chat.services.flow_links import link_templates_to_flow_chats
            with app.app_context():
                linked = link_templates_to_flow_chats()
            print(f"Done. Linked {linked} chat(s).")
        except Exception as e:
            sys.exit(f"Linking chats failed: {e}")

        # Conversations whose chat window ended before ended_at existed.
        print("\nMarking conversations in ended windows as finished...")
        try:
            from llm_chat.services.conversation_end import backfill_window_closed
            with app.app_context():
                marked = backfill_window_closed()
            print(f"Done. Marked {marked} conversation(s).")
        except Exception as e:
            sys.exit(f"Marking ended conversations failed: {e}")

        # Saved prompts turned off before hide and delete had their own columns.
        print("\nMarking saved prompts already turned off as deleted...")
        try:
            from llm_chat.utils.prompt_access import backfill_turned_off_prompts
            with app.app_context():
                marked = backfill_turned_off_prompts()
            print(f"Done. Marked {marked} prompt(s).")
        except Exception as e:
            sys.exit(f"Marking turned-off prompts failed: {e}")


if __name__ == '__main__':
    apply = '--apply' in sys.argv
    if not apply:
        print("=== DRY RUN (pass --apply to execute) ===\n")
    else:
        print("=== APPLYING MIGRATIONS ===\n")
    run_migration(apply=apply)
