-- =============================================================================
-- CloudMed - PostgreSQL schema and database security model (Cloud SQL)
--
-- Applied by app/db_init.py while connected as the Cloud SQL administrator
-- ("postgres", the owner of every object below). All statements are
-- idempotent, so the file can be applied again after changes.
--
-- Security model ("securing the database with role-based policies"):
--   * cloudmed_app       LOGIN role used by the API pods: data manipulation
--                      only (no CREATE/ALTER/DROP/TRUNCATE), column-level
--                      grants, every table protected by row-level security.
--   * cloudmed_readonly  LOGIN role for analytics: read-only metadata, never
--                      conversation text or credentials.
--   * Row-level-security policies read the transaction-local settings
--     app.user_id / app.role, which the API sets from the verified JWT
--     (app/db.py). PostgreSQL itself therefore enforces data ownership.
--   * Login and registration go through SECURITY DEFINER functions, so the
--     API role can never bulk-read the password_hash column or the e-mail
--     confirmation codes.
--   * The doctor directory is read-only for both roles; appointments are
--     private to the patient who booked them.
--
-- There is no migration tool: this file runs on every deployment, so later
-- additions are written as ADD COLUMN IF NOT EXISTS / CREATE ... IF NOT EXISTS
-- and never drop or rewrite existing data.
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

-- E-mail address, its confirmation state and the linked Google identity.
-- Accounts created before these columns existed (and the bootstrap admin) have
-- no e-mail address and count as confirmed.
ALTER TABLE users
    ADD COLUMN IF NOT EXISTS email             TEXT CHECK (email = lower(email) AND char_length(email) <= 254
                                                           AND email ~ '^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$'),
    ADD COLUMN IF NOT EXISTS email_verified_at TIMESTAMPTZ,                  -- NULL = confirmation code not entered yet
    ADD COLUMN IF NOT EXISTS verify_code_hash  TEXT,                         -- HMAC of the 6-digit code, never the code
    ADD COLUMN IF NOT EXISTS verify_expires_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS verify_attempts   SMALLINT NOT NULL DEFAULT 0,  -- wrong guesses for the current code
    ADD COLUMN IF NOT EXISTS verify_sent_at    TIMESTAMPTZ,                  -- throttles "send the code again"
    ADD COLUMN IF NOT EXISTS google_sub        TEXT;                         -- Google account id ("sub" claim)
CREATE UNIQUE INDEX IF NOT EXISTS users_email_key      ON users (email);
CREATE UNIQUE INDEX IF NOT EXISTS users_google_sub_key ON users (google_sub);

-- Doctor referral generated by the LLM for a consultation (app/services/referral.py).
ALTER TABLE consultations ADD COLUMN IF NOT EXISTS referral JSONB;

-- Doctor directory. Demo data: real hospitals with fictional doctors, loaded from
-- data/doctors.json by app/db_init.py ("code" is the stable key of that file).
CREATE TABLE IF NOT EXISTS hospitals (
    id        BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code      TEXT             NOT NULL UNIQUE,
    name      TEXT             NOT NULL,
    city      TEXT             NOT NULL,
    address   TEXT             NOT NULL,
    latitude  DOUBLE PRECISION NOT NULL,
    longitude DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS doctors (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code        TEXT       NOT NULL UNIQUE,
    hospital_id BIGINT     NOT NULL REFERENCES hospitals (id) ON DELETE CASCADE,
    full_name   TEXT       NOT NULL,
    title       TEXT       NOT NULL CHECK (title IN ('professor', 'specialist', 'surgeon', 'general_practitioner')),
    specialty   TEXT       NOT NULL,              -- one of app/services/directory.py SPECIALTIES
    bio         TEXT       NOT NULL,
    languages   TEXT[]     NOT NULL DEFAULT '{}',
    education   JSONB      NOT NULL DEFAULT '[]', -- CV: [{degree, school, country, year}]
    experience  JSONB      NOT NULL DEFAULT '[]', -- CV: [{role, place, country, years}]
    weekdays    SMALLINT[] NOT NULL,              -- clinic days, ISO numbering (1 = Monday)
    day_start   TIME       NOT NULL,              -- clinic hours in Turkey time; 30-minute slots
    day_end     TIME       NOT NULL
);
CREATE INDEX IF NOT EXISTS doctors_specialty_idx ON doctors (specialty);

CREATE TABLE IF NOT EXISTS appointments (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id         BIGINT      NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    doctor_id       BIGINT      NOT NULL REFERENCES doctors (id) ON DELETE CASCADE,
    consultation_id BIGINT      REFERENCES consultations (id) ON DELETE SET NULL,
    starts_at       TIMESTAMPTZ NOT NULL,
    triage          JSONB,                             -- copy of the referral that led to the booking
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (doctor_id, starts_at)                      -- the database itself prevents double booking
);
CREATE INDEX IF NOT EXISTS appointments_user_id_idx ON appointments (user_id);


-- -----------------------------------------------------------------------------
-- 2. Login roles (their passwords are set by app/db_init.py from Secret Manager)
-- -----------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'cloudmed_app') THEN
        CREATE ROLE cloudmed_app LOGIN;       -- the API pods
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'cloudmed_readonly') THEN
        CREATE ROLE cloudmed_readonly LOGIN;  -- analysts / reporting
    END IF;
END
$$;


-- -----------------------------------------------------------------------------
-- 3. Privileges - least privilege, nothing granted to PUBLIC
-- -----------------------------------------------------------------------------
REVOKE ALL ON users, consultations, messages, knowledge_entries, hospitals, doctors, appointments FROM PUBLIC;

-- API role: data manipulation only.
-- no password_hash, no confirmation-code columns
GRANT SELECT (id, username, role, created_at, email, email_verified_at), UPDATE (role), DELETE ON users TO cloudmed_app;
GRANT SELECT, INSERT, DELETE ON consultations TO cloudmed_app;
GRANT UPDATE (title, updated_at, referral) ON consultations TO cloudmed_app;
GRANT SELECT, INSERT ON messages TO cloudmed_app;  -- append-only conversation history
GRANT SELECT, INSERT, DELETE ON knowledge_entries TO cloudmed_app;
GRANT UPDATE (question, answer, label, source, updated_at) ON knowledge_entries TO cloudmed_app;
GRANT SELECT ON hospitals, doctors TO cloudmed_app;            -- directory: read-only, maintained by db_init
GRANT SELECT, INSERT, DELETE ON appointments TO cloudmed_app;  -- booked or cancelled, never edited

-- Analytics role: read-only, no conversation text, no credentials.
GRANT SELECT ON knowledge_entries TO cloudmed_readonly;
GRANT SELECT (id, user_id, language, created_at, updated_at) ON consultations TO cloudmed_readonly;
GRANT SELECT ON hospitals, doctors TO cloudmed_readonly;
GRANT SELECT (id, doctor_id, starts_at, created_at) ON appointments TO cloudmed_readonly;  -- no patient, no triage text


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
ALTER TABLE hospitals         ENABLE ROW LEVEL SECURITY;
ALTER TABLE doctors           ENABLE ROW LEVEL SECURITY;
ALTER TABLE appointments      ENABLE ROW LEVEL SECURITY;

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

-- doctor directory: readable by every role that has SELECT; nobody has a write grant.
DROP POLICY IF EXISTS hospitals_read ON hospitals;
CREATE POLICY hospitals_read ON hospitals FOR SELECT
    USING (true);
DROP POLICY IF EXISTS doctors_read ON doctors;
CREATE POLICY doctors_read ON doctors FOR SELECT
    USING (true);

-- appointments: private to the patient, and only bookable for one of their own consultations.
DROP POLICY IF EXISTS appointments_owner ON appointments;
CREATE POLICY appointments_owner ON appointments FOR ALL TO cloudmed_app
    USING (user_id = app_user_id())
    WITH CHECK (user_id = app_user_id()
                AND (consultation_id IS NULL
                     OR EXISTS (SELECT 1 FROM consultations c
                                WHERE c.id = appointments.consultation_id AND c.user_id = app_user_id())));
DROP POLICY IF EXISTS appointments_analytics ON appointments;
CREATE POLICY appointments_analytics ON appointments FOR SELECT TO cloudmed_readonly
    USING (true);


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


-- -----------------------------------------------------------------------------
-- 6. E-mail confirmation, sign-in with Google and free appointment times
--    (also SECURITY DEFINER). The functions of section 5 are kept unchanged so
--    pods of the previous release keep working during a rolling update.
-- -----------------------------------------------------------------------------
-- Login by username or e-mail address; "verified" tells whether the account may sign in.
CREATE OR REPLACE FUNCTION auth_find_login(p_login TEXT)
    RETURNS TABLE (id BIGINT, username TEXT, password_hash TEXT, role TEXT, email TEXT, verified BOOLEAN)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
    AS $$
        SELECT u.id, u.username, u.password_hash, u.role, u.email,
               (u.email IS NULL OR u.email_verified_at IS NOT NULL)
        FROM public.users u
        WHERE u.username = lower(p_login) OR u.email = lower(p_login)
    $$;

-- Registration with an e-mail address. p_verified is true only when the server
-- has no mail service, i.e. when no confirmation code can be sent.
CREATE OR REPLACE FUNCTION auth_register_user(p_username TEXT, p_password_hash TEXT, p_email TEXT, p_verified BOOLEAN)
    RETURNS TABLE (id BIGINT, username TEXT, role TEXT, created_at TIMESTAMPTZ, email TEXT, email_verified BOOLEAN)
    LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = public, pg_temp
    AS $$
        INSERT INTO public.users (username, password_hash, role, email, email_verified_at)
        VALUES (lower(p_username), p_password_hash, 'user', lower(p_email), CASE WHEN p_verified THEN now() END)
        RETURNING users.id, users.username, users.role, users.created_at, users.email,
                  users.email_verified_at IS NOT NULL
    $$;

-- Store a new confirmation code (hashed) that is valid for 15 minutes.
-- Returns false if the account needs no code or the last one is under a minute old.
CREATE OR REPLACE FUNCTION auth_set_email_code(p_user_id BIGINT, p_code_hash TEXT)
    RETURNS BOOLEAN
    LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = public, pg_temp
    AS $$
        WITH updated AS (
            UPDATE public.users u
            SET verify_code_hash = p_code_hash, verify_expires_at = now() + interval '15 minutes',
                verify_attempts = 0, verify_sent_at = now()
            WHERE u.id = p_user_id AND u.email IS NOT NULL AND u.email_verified_at IS NULL
              AND (u.verify_sent_at IS NULL OR u.verify_sent_at < now() - interval '60 seconds')
            RETURNING 1
        )
        SELECT EXISTS (SELECT 1 FROM updated)
    $$;

-- Check a confirmation code: 'verified', 'invalid', 'expired' or 'locked' (five wrong guesses).
-- The row is locked, so parallel guesses cannot get around the attempt counter.
CREATE OR REPLACE FUNCTION auth_confirm_email(p_user_id BIGINT, p_code_hash TEXT)
    RETURNS TEXT
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = public, pg_temp
    AS $$
    DECLARE
        account public.users%ROWTYPE;
    BEGIN
        SELECT * INTO account FROM public.users u WHERE u.id = p_user_id FOR UPDATE;
        IF NOT FOUND OR account.email_verified_at IS NOT NULL OR account.verify_code_hash IS NULL THEN
            RETURN 'invalid';
        ELSIF account.verify_expires_at < now() THEN
            RETURN 'expired';
        ELSIF account.verify_attempts >= 5 THEN
            RETURN 'locked';
        ELSIF account.verify_code_hash <> p_code_hash THEN
            UPDATE public.users u SET verify_attempts = u.verify_attempts + 1 WHERE u.id = p_user_id;
            RETURN 'invalid';
        END IF;
        UPDATE public.users u
        SET email_verified_at = now(), verify_code_hash = NULL, verify_expires_at = NULL
        WHERE u.id = p_user_id;
        RETURN 'verified';
    END
    $$;

-- Sign in with Google: find the account by Google id, else link the account that
-- has the same (Google-verified) address, else create one. An account whose address
-- was never confirmed may belong to somebody else who typed this address, so its
-- password is disabled ('!' matches no hash) when Google proves the real owner.
CREATE OR REPLACE FUNCTION auth_google_login(p_subject TEXT, p_email TEXT, p_username TEXT)
    RETURNS TABLE (id BIGINT, username TEXT, role TEXT)
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = public, pg_temp
    AS $$
    #variable_conflict use_column
    DECLARE
        v_id   BIGINT;
        v_name TEXT := p_username;
    BEGIN
        SELECT u.id INTO v_id FROM public.users u WHERE u.google_sub = p_subject;
        IF v_id IS NULL THEN
            UPDATE public.users u
            SET google_sub = p_subject,
                password_hash = CASE WHEN u.email_verified_at IS NULL THEN '!' ELSE u.password_hash END,
                email_verified_at = coalesce(u.email_verified_at, now()),
                verify_code_hash = NULL
            WHERE u.email = lower(p_email)
            RETURNING u.id INTO v_id;
        END IF;
        IF v_id IS NULL THEN
            WHILE EXISTS (SELECT 1 FROM public.users u WHERE u.username = v_name) LOOP
                v_name := left(p_username, 27) || '_' || lpad(floor(random() * 10000)::int::text, 4, '0');
            END LOOP;
            INSERT INTO public.users (username, password_hash, role, email, email_verified_at, google_sub)
            VALUES (v_name, '!', 'user', lower(p_email), now(), p_subject)
            RETURNING users.id INTO v_id;
        END IF;
        RETURN QUERY SELECT u.id, u.username, u.role FROM public.users u WHERE u.id = v_id;
    END
    $$;

-- Start times that are already taken for a doctor. Appointments are private
-- (appointments_owner), so this exposes the times only, never who booked them.
CREATE OR REPLACE FUNCTION doctor_booked_slots(p_doctor_id BIGINT)
    RETURNS SETOF TIMESTAMPTZ
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
    AS $$
        SELECT a.starts_at FROM public.appointments a WHERE a.doctor_id = p_doctor_id AND a.starts_at > now()
    $$;

REVOKE ALL ON FUNCTION auth_find_login(TEXT), auth_register_user(TEXT, TEXT, TEXT, BOOLEAN),
    auth_set_email_code(BIGINT, TEXT), auth_confirm_email(BIGINT, TEXT), auth_google_login(TEXT, TEXT, TEXT),
    doctor_booked_slots(BIGINT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION auth_find_login(TEXT), auth_register_user(TEXT, TEXT, TEXT, BOOLEAN),
    auth_set_email_code(BIGINT, TEXT), auth_confirm_email(BIGINT, TEXT), auth_google_login(TEXT, TEXT, TEXT),
    doctor_booked_slots(BIGINT) TO cloudmed_app;
