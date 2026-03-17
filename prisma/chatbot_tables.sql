-- =============================================================================
-- Chatbot Application Tables
-- =============================================================================
-- These tables are created by the AIChatbot application and do NOT come from
-- the main business database (onliest_test). They were added alongside the
-- 217 introspected business tables via `prisma db pull`.
--
-- Run this file if you need to recreate the chatbot tables on a fresh DB:
--   psql -h <host> -p <port> -U <user> -d <dbname> -f chatbot_tables.sql
--
-- Tables created (21 total):
--   1.  chatbot_user               - Chatbot auth users (separate from `users` table)
--   2.  chat_session               - Conversation sessions
--   3.  chat_message               - Individual messages per session
--   4.  chat_event_log             - Telemetry / event tracking per turn
--   5.  chat_feedback              - Thumbs up/down feedback from users
--   6.  support_ticket             - Escalated support tickets
--   7.  session_features           - Per-session learning features (TQS, KGS, etc.)
--   8.  correction_memory          - User correction instructions (session + long-term)
--   9.  handoff_queue              - Human handoff escalation queue
--   10. learning_job_run           - Batch learning job tracking
--   11. learning_daily_metrics     - Daily aggregated TQS/KGS/rephrase metrics
--   12. learning_consent_preference - User opt-in/out for learning & telemetry
--   13. learning_exclusion_audit   - Records excluded from learning pipeline
--   14. wrqs_config_version        - Weighted response quality scoring config
--   15. release_component_version  - Canary/stable release component tracking
--   16. golden_conversation_case   - Golden test cases for regression testing
--   17. golden_conversation_run    - Results of golden test runs
--   18. canary_rollout_run         - Canary rollout execution records
--   19. policy_audit               - Content moderation / policy decision log
--   20. knowledge_gap_items        - Unanswered question tracking
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. chatbot_user
--    Chatbot-specific auth users. Uses integer PK to avoid conflict with the
--    existing `users` table (UUID PK). customer_id is a plain TEXT reference
--    to your business customer without a hard FK constraint.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chatbot_user (
    id              SERIAL      NOT NULL,
    email           TEXT        NOT NULL,
    hashed_password TEXT        NOT NULL,
    name            TEXT,
    customer_id     TEXT,
    created_at      TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at      TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chatbot_user_pkey PRIMARY KEY (id)
);
CREATE UNIQUE INDEX IF NOT EXISTS chatbot_user_email_key ON chatbot_user(email);

-- -----------------------------------------------------------------------------
-- 2. chat_session
--    One row per conversation session (UUID string PK).
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chat_session (
    id         TEXT         NOT NULL,
    created_at TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chat_session_pkey PRIMARY KEY (id)
);

-- -----------------------------------------------------------------------------
-- 3. chat_message
--    Individual messages within a session. role = 'user' | 'assistant'.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chat_message (
    id         TEXT         NOT NULL,
    session_id TEXT         NOT NULL,
    role       TEXT         NOT NULL,
    content    TEXT         NOT NULL,
    trace_json TEXT,
    created_at TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chat_message_pkey PRIMARY KEY (id)
);
CREATE INDEX IF NOT EXISTS chat_message_session_id_created_at_idx
    ON chat_message(session_id, created_at);

-- -----------------------------------------------------------------------------
-- 4. chat_event_log
--    Telemetry: one row per event per turn (intent_detected, sql_executed, etc.)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chat_event_log (
    id                       TEXT         NOT NULL,
    request_id               TEXT         NOT NULL,
    session_id               TEXT         NOT NULL,
    turn_index               INTEGER      NOT NULL,
    event_type               TEXT         NOT NULL,
    message_id               TEXT,
    user_id                  INTEGER,
    customer_id              TEXT,
    content_hash             TEXT,
    content_redacted         TEXT,
    payload_json             TEXT,
    learning_allowed         BOOLEAN      NOT NULL DEFAULT true,
    learning_exclusion_reason TEXT,
    created_at               TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chat_event_log_pkey PRIMARY KEY (id)
);
CREATE INDEX IF NOT EXISTS chat_event_log_request_id_idx
    ON chat_event_log(request_id);
CREATE INDEX IF NOT EXISTS chat_event_log_session_id_turn_index_idx
    ON chat_event_log(session_id, turn_index);
CREATE INDEX IF NOT EXISTS chat_event_log_event_type_created_at_idx
    ON chat_event_log(event_type, created_at);
CREATE INDEX IF NOT EXISTS chat_event_log_user_id_created_at_idx
    ON chat_event_log(user_id, created_at);

-- -----------------------------------------------------------------------------
-- 5. chat_feedback
--    Thumbs up / thumbs down feedback per message.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chat_feedback (
    id                        TEXT         NOT NULL,
    session_id                TEXT         NOT NULL,
    message_id                TEXT,
    user_id                   INTEGER,
    customer_id               TEXT,
    feedback_type             TEXT         NOT NULL,
    content_hash              TEXT,
    content_redacted          TEXT,
    payload_json              TEXT,
    learning_allowed          BOOLEAN      NOT NULL DEFAULT true,
    learning_exclusion_reason TEXT,
    created_at                TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chat_feedback_pkey PRIMARY KEY (id)
);
CREATE INDEX IF NOT EXISTS chat_feedback_session_id_created_at_idx
    ON chat_feedback(session_id, created_at);
CREATE INDEX IF NOT EXISTS chat_feedback_message_id_created_at_idx
    ON chat_feedback(message_id, created_at);
CREATE INDEX IF NOT EXISTS chat_feedback_feedback_type_created_at_idx
    ON chat_feedback(feedback_type, created_at);

-- -----------------------------------------------------------------------------
-- 6. support_ticket
--    Escalated issues raised by users during chat.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS support_ticket (
    id                          TEXT         NOT NULL,
    session_id                  TEXT         NOT NULL,
    user_id                     INTEGER,
    customer_id                 TEXT,
    category                    TEXT         NOT NULL,
    body                        TEXT         NOT NULL,
    unanswered_question_summary TEXT,
    status                      TEXT         NOT NULL DEFAULT 'open',
    created_at                  TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at                  TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT support_ticket_pkey PRIMARY KEY (id)
);
CREATE INDEX IF NOT EXISTS support_ticket_session_id_idx ON support_ticket(session_id);
CREATE INDEX IF NOT EXISTS support_ticket_user_id_idx    ON support_ticket(user_id);

-- -----------------------------------------------------------------------------
-- 7. session_features
--    Adaptive learning state per session (rephrase count, TQS, KGS overrides).
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS session_features (
    session_id                TEXT         NOT NULL,
    user_id                   INTEGER,
    customer_id               TEXT,
    turn_index                INTEGER      NOT NULL DEFAULT 0,
    rephrase_count            INTEGER      NOT NULL DEFAULT 0,
    explain_clicks            INTEGER      NOT NULL DEFAULT 0,
    handoff_clicks            INTEGER      NOT NULL DEFAULT 0,
    lang_pref                 TEXT,
    short_answer_pref         BOOLEAN,
    last_tqs                  INTEGER,
    last_kgs                  INTEGER,
    clarify_mode              BOOLEAN      NOT NULL DEFAULT false,
    rag_top_k_override        INTEGER,
    query_expansion_enabled   BOOLEAN      NOT NULL DEFAULT false,
    wrqs_weight_overrides_json TEXT,
    adaptation_expires_turn   INTEGER,
    created_at                TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at                TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT session_features_pkey PRIMARY KEY (session_id)
);
CREATE INDEX IF NOT EXISTS session_features_user_id_updated_at_idx
    ON session_features(user_id, updated_at);

-- -----------------------------------------------------------------------------
-- 8. correction_memory
--    User corrections stored as session or long-term memory instructions.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS correction_memory (
    id                  TEXT         NOT NULL,
    session_id          TEXT         NOT NULL,
    message_id          TEXT,
    user_id             INTEGER,
    customer_id         TEXT,
    source_feedback_id  TEXT,
    memory_scope        TEXT         NOT NULL,
    instruction_redacted TEXT        NOT NULL,
    instruction_hash    TEXT         NOT NULL,
    consent_long_term   BOOLEAN      NOT NULL DEFAULT false,
    active              BOOLEAN      NOT NULL DEFAULT true,
    created_at          TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT correction_memory_pkey PRIMARY KEY (id)
);
CREATE INDEX IF NOT EXISTS correction_memory_session_id_created_at_idx
    ON correction_memory(session_id, created_at);
CREATE INDEX IF NOT EXISTS correction_memory_user_id_created_at_idx
    ON correction_memory(user_id, created_at);
CREATE INDEX IF NOT EXISTS correction_memory_memory_scope_created_at_idx
    ON correction_memory(memory_scope, created_at);

-- -----------------------------------------------------------------------------
-- 9. handoff_queue
--    Queue of sessions escalated to a human agent.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS handoff_queue (
    id          TEXT         NOT NULL,
    session_id  TEXT         NOT NULL,
    message_id  TEXT,
    user_id     INTEGER,
    customer_id TEXT,
    reason_code TEXT         NOT NULL,
    priority    TEXT         NOT NULL DEFAULT 'MEDIUM',
    status      TEXT         NOT NULL DEFAULT 'OPEN',
    payload_json TEXT,
    created_at  TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at  TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT handoff_queue_pkey PRIMARY KEY (id)
);
CREATE INDEX IF NOT EXISTS handoff_queue_status_created_at_idx
    ON handoff_queue(status, created_at);
CREATE INDEX IF NOT EXISTS handoff_queue_session_id_created_at_idx
    ON handoff_queue(session_id, created_at);

-- -----------------------------------------------------------------------------
-- 10. learning_job_run
--     Tracks offline learning batch job executions.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS learning_job_run (
    id          TEXT         NOT NULL,
    job_type    TEXT         NOT NULL,
    window_start DATE        NOT NULL,
    window_end  DATE         NOT NULL,
    status      TEXT         NOT NULL,
    summary_json TEXT,
    config_hash TEXT,
    created_at  TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at  TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT learning_job_run_pkey PRIMARY KEY (id)
);
CREATE UNIQUE INDEX IF NOT EXISTS learning_job_run_job_type_window_start_window_end_key
    ON learning_job_run(job_type, window_start, window_end);

-- -----------------------------------------------------------------------------
-- 11. learning_daily_metrics
--     Daily aggregated quality scores (TQS, KGS, rephrase rate, etc.)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS learning_daily_metrics (
    id                TEXT         NOT NULL,
    metric_date       DATE         NOT NULL,
    avg_tqs           DOUBLE PRECISION NOT NULL DEFAULT 0,
    avg_kgs           DOUBLE PRECISION NOT NULL DEFAULT 0,
    rephrase_rate     DOUBLE PRECISION NOT NULL DEFAULT 0,
    handoff_rate      DOUBLE PRECISION NOT NULL DEFAULT 0,
    feedback_down_rate DOUBLE PRECISION NOT NULL DEFAULT 0,
    created_at        TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at        TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT learning_daily_metrics_pkey PRIMARY KEY (id)
);
CREATE UNIQUE INDEX IF NOT EXISTS learning_daily_metrics_metric_date_key
    ON learning_daily_metrics(metric_date);

-- -----------------------------------------------------------------------------
-- 12. learning_consent_preference
--     User opt-in/out for long-term personalization and telemetry learning.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS learning_consent_preference (
    id                               TEXT         NOT NULL,
    user_id                          INTEGER      NOT NULL,
    customer_id                      TEXT,
    long_term_personalization_opt_in BOOLEAN      NOT NULL DEFAULT false,
    telemetry_learning_opt_in        BOOLEAN      NOT NULL DEFAULT true,
    created_at                       TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at                       TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT learning_consent_preference_pkey PRIMARY KEY (id)
);
CREATE UNIQUE INDEX IF NOT EXISTS learning_consent_preference_user_id_key
    ON learning_consent_preference(user_id);

-- -----------------------------------------------------------------------------
-- 13. learning_exclusion_audit
--     Records content excluded from the learning pipeline (policy/consent).
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS learning_exclusion_audit (
    id                   TEXT         NOT NULL,
    request_id           TEXT         NOT NULL,
    session_id           TEXT         NOT NULL,
    message_id           TEXT,
    user_id              INTEGER,
    customer_id          TEXT,
    exclusion_reason_code TEXT        NOT NULL,
    policy_reason_code   TEXT,
    content_hash         TEXT         NOT NULL,
    content_redacted     TEXT         NOT NULL,
    created_at           TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT learning_exclusion_audit_pkey PRIMARY KEY (id)
);
CREATE INDEX IF NOT EXISTS learning_exclusion_audit_request_id_idx
    ON learning_exclusion_audit(request_id);
CREATE INDEX IF NOT EXISTS learning_exclusion_audit_session_id_created_at_idx
    ON learning_exclusion_audit(session_id, created_at);

-- -----------------------------------------------------------------------------
-- 14. wrqs_config_version
--     Weighted Response Quality Score config versions (positive + penalty weights).
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS wrqs_config_version (
    id                   TEXT         NOT NULL,
    version              INTEGER      NOT NULL,
    positive_weights_json TEXT        NOT NULL,
    penalty_weights_json TEXT         NOT NULL,
    is_active            BOOLEAN      NOT NULL DEFAULT false,
    created_at           TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT wrqs_config_version_pkey PRIMARY KEY (id)
);
CREATE UNIQUE INDEX IF NOT EXISTS wrqs_config_version_version_key
    ON wrqs_config_version(version);

-- -----------------------------------------------------------------------------
-- 15. release_component_version
--     Tracks component versions for canary / stable release management.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS release_component_version (
    id            TEXT         NOT NULL,
    component_key TEXT         NOT NULL,
    version_hash  TEXT         NOT NULL,
    status        TEXT         NOT NULL DEFAULT 'STABLE',
    canary_percent INTEGER     NOT NULL DEFAULT 0,
    created_at    TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT release_component_version_pkey PRIMARY KEY (id)
);
CREATE UNIQUE INDEX IF NOT EXISTS release_component_version_component_key_version_hash_key
    ON release_component_version(component_key, version_hash);

-- -----------------------------------------------------------------------------
-- 16. golden_conversation_case
--     Test cases used for regression / golden path testing.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS golden_conversation_case (
    id                  TEXT         NOT NULL,
    case_key            TEXT         NOT NULL,
    prompt_text         TEXT         NOT NULL,
    expected_allow      BOOLEAN      NOT NULL,
    expected_reason_code TEXT,
    expected_intent     TEXT,
    enabled             BOOLEAN      NOT NULL DEFAULT true,
    created_at          TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at          TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT golden_conversation_case_pkey PRIMARY KEY (id)
);
CREATE UNIQUE INDEX IF NOT EXISTS golden_conversation_case_case_key_key
    ON golden_conversation_case(case_key);

-- -----------------------------------------------------------------------------
-- 17. golden_conversation_run
--     Results of executing the golden test suite.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS golden_conversation_run (
    id                  TEXT             NOT NULL,
    triggered_by_user_id INTEGER,
    pass_rate           DOUBLE PRECISION NOT NULL DEFAULT 0,
    status              TEXT             NOT NULL,
    created_at          TIMESTAMP(3)     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT golden_conversation_run_pkey PRIMARY KEY (id)
);

-- -----------------------------------------------------------------------------
-- 18. canary_rollout_run
--     Tracks canary deployment executions and rollback decisions.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS canary_rollout_run (
    id                   TEXT         NOT NULL,
    triggered_by_user_id INTEGER,
    canary_percent       INTEGER      NOT NULL,
    rollback_triggered   BOOLEAN      NOT NULL DEFAULT false,
    status               TEXT         NOT NULL,
    created_at           TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at           TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT canary_rollout_run_pkey PRIMARY KEY (id)
);

-- -----------------------------------------------------------------------------
-- 19. policy_audit
--     Log of content moderation / policy gate decisions.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS policy_audit (
    id            TEXT         NOT NULL,
    request_id    TEXT         NOT NULL,
    session_id    TEXT         NOT NULL,
    user_id       INTEGER,
    user_state    TEXT         NOT NULL,
    message       TEXT         NOT NULL,
    policy_intent TEXT         NOT NULL,
    allow         BOOLEAN      NOT NULL,
    reason_code   TEXT,
    created_at    TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT policy_audit_pkey PRIMARY KEY (id)
);
CREATE INDEX IF NOT EXISTS policy_audit_request_id_idx
    ON policy_audit(request_id);
CREATE INDEX IF NOT EXISTS policy_audit_session_id_created_at_idx
    ON policy_audit(session_id, created_at);

-- -----------------------------------------------------------------------------
-- 20. knowledge_gap_items
--     Tracks questions the bot could not answer (for knowledge base improvement).
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS knowledge_gap_items (
    id              TEXT         NOT NULL,
    topic_key       TEXT         NOT NULL,
    intent          TEXT         NOT NULL,
    status          TEXT         NOT NULL DEFAULT 'NEW',
    score           INTEGER      NOT NULL,
    occurrence_count INTEGER     NOT NULL DEFAULT 1,
    first_seen_at   TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen_at    TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at      TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT knowledge_gap_items_pkey PRIMARY KEY (id)
);
CREATE UNIQUE INDEX IF NOT EXISTS knowledge_gap_items_topic_key_intent_key
    ON knowledge_gap_items(topic_key, intent);

-- =============================================================================
-- Foreign Key Constraints
-- =============================================================================

-- chat_message → chat_session
ALTER TABLE chat_message
    ADD CONSTRAINT chat_message_session_id_fkey
    FOREIGN KEY (session_id) REFERENCES chat_session(id)
    ON DELETE CASCADE ON UPDATE CASCADE;

-- chat_event_log → chat_session, chat_message, chatbot_user
ALTER TABLE chat_event_log
    ADD CONSTRAINT chat_event_log_session_id_fkey
    FOREIGN KEY (session_id) REFERENCES chat_session(id)
    ON DELETE CASCADE ON UPDATE CASCADE;
ALTER TABLE chat_event_log
    ADD CONSTRAINT chat_event_log_message_id_fkey
    FOREIGN KEY (message_id) REFERENCES chat_message(id)
    ON DELETE SET NULL ON UPDATE CASCADE;
ALTER TABLE chat_event_log
    ADD CONSTRAINT chat_event_log_user_id_fkey
    FOREIGN KEY (user_id) REFERENCES chatbot_user(id)
    ON DELETE SET NULL ON UPDATE CASCADE;

-- chat_feedback → chat_session, chat_message, chatbot_user
ALTER TABLE chat_feedback
    ADD CONSTRAINT chat_feedback_session_id_fkey
    FOREIGN KEY (session_id) REFERENCES chat_session(id)
    ON DELETE CASCADE ON UPDATE CASCADE;
ALTER TABLE chat_feedback
    ADD CONSTRAINT chat_feedback_message_id_fkey
    FOREIGN KEY (message_id) REFERENCES chat_message(id)
    ON DELETE SET NULL ON UPDATE CASCADE;
ALTER TABLE chat_feedback
    ADD CONSTRAINT chat_feedback_user_id_fkey
    FOREIGN KEY (user_id) REFERENCES chatbot_user(id)
    ON DELETE SET NULL ON UPDATE CASCADE;

-- support_ticket → chat_session, chatbot_user
ALTER TABLE support_ticket
    ADD CONSTRAINT support_ticket_session_id_fkey
    FOREIGN KEY (session_id) REFERENCES chat_session(id)
    ON DELETE CASCADE ON UPDATE CASCADE;
ALTER TABLE support_ticket
    ADD CONSTRAINT support_ticket_user_id_fkey
    FOREIGN KEY (user_id) REFERENCES chatbot_user(id)
    ON DELETE SET NULL ON UPDATE CASCADE;

-- session_features → chat_session, chatbot_user
ALTER TABLE session_features
    ADD CONSTRAINT session_features_session_id_fkey
    FOREIGN KEY (session_id) REFERENCES chat_session(id)
    ON DELETE CASCADE ON UPDATE CASCADE;
ALTER TABLE session_features
    ADD CONSTRAINT session_features_user_id_fkey
    FOREIGN KEY (user_id) REFERENCES chatbot_user(id)
    ON DELETE SET NULL ON UPDATE CASCADE;

-- correction_memory → chat_session, chat_message, chatbot_user, chat_feedback
ALTER TABLE correction_memory
    ADD CONSTRAINT correction_memory_session_id_fkey
    FOREIGN KEY (session_id) REFERENCES chat_session(id)
    ON DELETE CASCADE ON UPDATE CASCADE;
ALTER TABLE correction_memory
    ADD CONSTRAINT correction_memory_message_id_fkey
    FOREIGN KEY (message_id) REFERENCES chat_message(id)
    ON DELETE SET NULL ON UPDATE CASCADE;
ALTER TABLE correction_memory
    ADD CONSTRAINT correction_memory_user_id_fkey
    FOREIGN KEY (user_id) REFERENCES chatbot_user(id)
    ON DELETE SET NULL ON UPDATE CASCADE;
ALTER TABLE correction_memory
    ADD CONSTRAINT correction_memory_source_feedback_id_fkey
    FOREIGN KEY (source_feedback_id) REFERENCES chat_feedback(id)
    ON DELETE SET NULL ON UPDATE CASCADE;

-- handoff_queue → chat_session, chat_message, chatbot_user
ALTER TABLE handoff_queue
    ADD CONSTRAINT handoff_queue_session_id_fkey
    FOREIGN KEY (session_id) REFERENCES chat_session(id)
    ON DELETE CASCADE ON UPDATE CASCADE;
ALTER TABLE handoff_queue
    ADD CONSTRAINT handoff_queue_message_id_fkey
    FOREIGN KEY (message_id) REFERENCES chat_message(id)
    ON DELETE SET NULL ON UPDATE CASCADE;
ALTER TABLE handoff_queue
    ADD CONSTRAINT handoff_queue_user_id_fkey
    FOREIGN KEY (user_id) REFERENCES chatbot_user(id)
    ON DELETE SET NULL ON UPDATE CASCADE;

-- learning_consent_preference → chatbot_user
ALTER TABLE learning_consent_preference
    ADD CONSTRAINT learning_consent_preference_user_id_fkey
    FOREIGN KEY (user_id) REFERENCES chatbot_user(id)
    ON DELETE CASCADE ON UPDATE CASCADE;

-- learning_exclusion_audit → chat_session, chat_message, chatbot_user
ALTER TABLE learning_exclusion_audit
    ADD CONSTRAINT learning_exclusion_audit_session_id_fkey
    FOREIGN KEY (session_id) REFERENCES chat_session(id)
    ON DELETE CASCADE ON UPDATE CASCADE;
ALTER TABLE learning_exclusion_audit
    ADD CONSTRAINT learning_exclusion_audit_message_id_fkey
    FOREIGN KEY (message_id) REFERENCES chat_message(id)
    ON DELETE SET NULL ON UPDATE CASCADE;
ALTER TABLE learning_exclusion_audit
    ADD CONSTRAINT learning_exclusion_audit_user_id_fkey
    FOREIGN KEY (user_id) REFERENCES chatbot_user(id)
    ON DELETE SET NULL ON UPDATE CASCADE;

-- golden_conversation_run → chatbot_user
ALTER TABLE golden_conversation_run
    ADD CONSTRAINT golden_conversation_run_triggered_by_user_id_fkey
    FOREIGN KEY (triggered_by_user_id) REFERENCES chatbot_user(id)
    ON DELETE SET NULL ON UPDATE CASCADE;

-- canary_rollout_run → chatbot_user
ALTER TABLE canary_rollout_run
    ADD CONSTRAINT canary_rollout_run_triggered_by_user_id_fkey
    FOREIGN KEY (triggered_by_user_id) REFERENCES chatbot_user(id)
    ON DELETE SET NULL ON UPDATE CASCADE;

-- policy_audit → chatbot_user
ALTER TABLE policy_audit
    ADD CONSTRAINT policy_audit_user_id_fkey
    FOREIGN KEY (user_id) REFERENCES chatbot_user(id)
    ON DELETE SET NULL ON UPDATE CASCADE;
