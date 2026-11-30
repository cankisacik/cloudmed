-- =============================================================================
-- CloudMed - PostgreSQL schema and database security model (Cloud SQL)
--
-- Applied by app/db_init.py while connected as the Cloud SQL administrator
-- ("postgres", the owner of every object below). All statements are
-- idempotent, so the file can be applied again after changes.
--
-- Security model ("securing the database with role-based policies"):
--   * cloudmed_app       LOGIN role used by the Cloud Run API: data manipulation
--                      only (no CREATE/ALTER/DROP/TRUNCATE), column-level
--                      grants, every table protected by row-level security.
--   * cloudmed_readonly  LOGIN role for analytics: read-only metadata, never
--                      conversation text or credentials.
--   * Row-level-security policies read the transaction-local settings
--     app.user_id / app.role, which the API sets from the verified JWT
--     (app/db.py). PostgreSQL itself therefore enforces data ownership.
--   * Login and registration go through SECURITY DEFINER functions, so the
--     API role can never bulk-read the password_hash column.
--   * PostgreSQL >= 15 grants no CREATE on schema public to PUBLIC, so the
--     login roles cannot create objects either.
-- =============================================================================


-- -----------------------------------------------------------------------------
-- 1. Tables
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    username      TEXT        NOT NULL UNIQUE CHECK (username ~ '^[a-z0-9_.-]{3,32}$'),
    password_hash TEXT        NOT NULL,  -- pbkdf2_sha256$<iterations>$<salt>$<hash>, never plaintext
    role          TEXT        NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS consultations (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id    BIGINT      NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    title      TEXT        NOT NULL CHECK (char_length(title) BETWEEN 1 AND 200),
    language   TEXT        NOT NULL DEFAULT 'en' CHECK (language IN ('en', 'tr')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS consultations_user_id_idx ON consultations (user_id);

CREATE TABLE IF NOT EXISTS messages (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    consultation_id BIGINT      NOT NULL REFERENCES consultations (id) ON DELETE CASCADE,
    role            TEXT        NOT NULL CHECK (role IN ('user', 'assistant')),
    content         TEXT        NOT NULL,
    sources         BIGINT[]    NOT NULL DEFAULT '{}',  -- knowledge_entries ids given to the LLM
    safety          JSONB,                              -- guardrail verdicts
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_consultation_id_idx ON messages (consultation_id);

CREATE TABLE IF NOT EXISTS knowledge_entries (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    question   TEXT        NOT NULL UNIQUE,
    answer     TEXT        NOT NULL,
    label      TEXT,
    source     TEXT        NOT NULL DEFAULT 'manual',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- full-text search vector maintained by PostgreSQL itself (used for retrieval)
    search     TSVECTOR GENERATED ALWAYS AS (
                   to_tsvector('english', coalesce(label, '') || ' ' || question || ' ' || answer)
               ) STORED
);
CREATE INDEX IF NOT EXISTS knowledge_entries_search_idx ON knowledge_entries USING GIN (search);


-- -----------------------------------------------------------------------------
-- 2. Login roles (their passwords are set by app/db_init.py from Secret Manager)
-- -----------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'cloudmed_app') THEN
        CREATE ROLE cloudmed_app LOGIN;       -- the Cloud Run API
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'cloudmed_readonly') THEN
        CREATE ROLE cloudmed_readonly LOGIN;  -- analysts / reporting
    END IF;
END
$$;


-- -----------------------------------------------------------------------------
-- 3. Privileges - least privilege, nothing granted to PUBLIC
-- -----------------------------------------------------------------------------
REVOKE ALL ON users, consultations, messages, knowledge_entries FROM PUBLIC;

-- API role: data manipulation only.
GRANT SELECT (id, username, role, created_at), UPDATE (role), DELETE ON users TO cloudmed_app;  -- no password_hash
GRANT SELECT, INSERT, DELETE ON consultations TO cloudmed_app;
GRANT UPDATE (title, updated_at) ON consultations TO cloudmed_app;
GRANT SELECT, INSERT ON messages TO cloudmed_app;  -- append-only conversation history
GRANT SELECT, INSERT, DELETE ON knowledge_entries TO cloudmed_app;
GRANT UPDATE (question, answer, label, source, updated_at) ON knowledge_entries TO cloudmed_app;

-- Analytics role: read-only, no conversation text, no credentials.
GRANT SELECT ON knowledge_entries TO cloudmed_readonly;
GRANT SELECT (id, user_id, language, created_at, updated_at) ON consultations TO cloudmed_readonly;


-- -----------------------------------------------------------------------------
-- 4. Row-level security
-- -----------------------------------------------------------------------------
-- Identity of the API caller, set per transaction by app/db.py.
CREATE OR REPLACE FUNCTION app_user_id() RETURNS BIGINT
    LANGUAGE sql STABLE
    AS $$ SELECT NULLIF(current_setting('app.user_id', true), '')::BIGINT $$;

CREATE OR REPLACE FUNCTION app_is_admin() RETURNS BOOLEAN
    LANGUAGE sql STABLE
    AS $$ SELECT coalesce(current_setting('app.role', true), '') = 'admin' $$;

ALTER TABLE users             ENABLE ROW LEVEL SECURITY;
ALTER TABLE consultations     ENABLE ROW LEVEL SECURITY;
ALTER TABLE messages          ENABLE ROW LEVEL SECURITY;
ALTER TABLE knowledge_entries ENABLE ROW LEVEL SECURITY;

-- users: everybody sees only their own account; admins manage all accounts.
DROP POLICY IF EXISTS users_select ON users;
CREATE POLICY users_select ON users FOR SELECT TO cloudmed_app
    USING (id = app_user_id() OR app_is_admin());
DROP POLICY IF EXISTS users_update ON users;
CREATE POLICY users_update ON users FOR UPDATE TO cloudmed_app
    USING (app_is_admin()) WITH CHECK (app_is_admin());
DROP POLICY IF EXISTS users_delete ON users;
CREATE POLICY users_delete ON users FOR DELETE TO cloudmed_app
    USING (app_is_admin());

-- consultations: private to their owner - not even administrators can read them.
DROP POLICY IF EXISTS consultations_owner ON consultations;
CREATE POLICY consultations_owner ON consultations FOR ALL TO cloudmed_app
    USING (user_id = app_user_id()) WITH CHECK (user_id = app_user_id());
DROP POLICY IF EXISTS consultations_analytics ON consultations;
CREATE POLICY consultations_analytics ON consultations FOR SELECT TO cloudmed_readonly
    USING (true);

-- messages: visible/insertable only inside the caller's own consultations.
DROP POLICY IF EXISTS messages_owner ON messages;
CREATE POLICY messages_owner ON messages FOR ALL TO cloudmed_app
    USING (EXISTS (SELECT 1 FROM consultations c
                   WHERE c.id = messages.consultation_id AND c.user_id = app_user_id()))
    WITH CHECK (EXISTS (SELECT 1 FROM consultations c
                        WHERE c.id = messages.consultation_id AND c.user_id = app_user_id()));

-- knowledge base: readable by every role that has SELECT, writable only by admins.
DROP POLICY IF EXISTS knowledge_read ON knowledge_entries;
CREATE POLICY knowledge_read ON knowledge_entries FOR SELECT
    USING (true);
DROP POLICY IF EXISTS knowledge_admin_insert ON knowledge_entries;
CREATE POLICY knowledge_admin_insert ON knowledge_entries FOR INSERT TO cloudmed_app
    WITH CHECK (app_is_admin());
DROP POLICY IF EXISTS knowledge_admin_update ON knowledge_entries;
CREATE POLICY knowledge_admin_update ON knowledge_entries FOR UPDATE TO cloudmed_app
    USING (app_is_admin()) WITH CHECK (app_is_admin());
DROP POLICY IF EXISTS knowledge_admin_delete ON knowledge_entries;
CREATE POLICY knowledge_admin_delete ON knowledge_entries FOR DELETE TO cloudmed_app
    USING (app_is_admin());


-- -----------------------------------------------------------------------------
-- 5. Authentication functions (SECURITY DEFINER = run with the owner's rights)
--    The API may call them, but cannot read the users table's password_hash
--    column directly. search_path is pinned to prevent object hijacking.
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION auth_get_user(p_username TEXT)
    RETURNS TABLE (id BIGINT, username TEXT, password_hash TEXT, role TEXT)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
    AS $$
        SELECT u.id, u.username, u.password_hash, u.role
        FROM public.users u
        WHERE u.username = lower(p_username)
    $$;

CREATE OR REPLACE FUNCTION auth_get_user_by_id(p_id BIGINT)
    RETURNS TABLE (id BIGINT, username TEXT, role TEXT)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
    AS $$
        SELECT u.id, u.username, u.role
        FROM public.users u
        WHERE u.id = p_id
    $$;

-- Self-registration always creates role 'user'; only an admin can promote.
CREATE OR REPLACE FUNCTION auth_register_user(p_username TEXT, p_password_hash TEXT)
    RETURNS TABLE (id BIGINT, username TEXT, role TEXT, created_at TIMESTAMPTZ)
    LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = public, pg_temp
    AS $$
        INSERT INTO public.users (username, password_hash, role)
        VALUES (lower(p_username), p_password_hash, 'user')
        RETURNING users.id, users.username, users.role, users.created_at
    $$;

REVOKE ALL ON FUNCTION auth_get_user(TEXT), auth_get_user_by_id(BIGINT), auth_register_user(TEXT, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION auth_get_user(TEXT), auth_get_user_by_id(BIGINT), auth_register_user(TEXT, TEXT)
    TO cloudmed_app;
