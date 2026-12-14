CREATE TABLE IF NOT EXISTS users (
    login_hash TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL
);

ALTER TABLE users
    ADD COLUMN IF NOT EXISTS channel_id UUID NOT NULL DEFAULT gen_random_uuid(),
    ADD COLUMN IF NOT EXISTS handle TEXT NOT NULL DEFAULT ('user_' || replace(gen_random_uuid()::text, '-', '')),
    ADD COLUMN IF NOT EXISTS display_name TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS bio TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS email TEXT,
    ADD COLUMN IF NOT EXISTS email_verified BOOLEAN NOT NULL DEFAULT FALSE;

CREATE UNIQUE INDEX IF NOT EXISTS users_channel_id_idx ON users (channel_id);
CREATE UNIQUE INDEX IF NOT EXISTS users_handle_idx ON users (handle);
CREATE UNIQUE INDEX IF NOT EXISTS users_email_idx ON users (email);

CREATE TABLE IF NOT EXISTS pending_email_verifications (
    id TEXT PRIMARY KEY,
    login_hash TEXT NOT NULL,
    purpose TEXT NOT NULL CONSTRAINT pending_email_verifications_valid_purpose
        CHECK (purpose IN ('register', 'change', 'password_change', 'reset')),
    password_hash TEXT,
    handle TEXT,
    email TEXT NOT NULL,
    code_digest TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    attempts_left SMALLINT NOT NULL DEFAULT 5
);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_constraint
               WHERE conrelid = 'pending_email_verifications'::regclass
                 AND conname = 'pending_email_verifications_purpose_check') THEN
        ALTER TABLE pending_email_verifications
            DROP CONSTRAINT pending_email_verifications_purpose_check,
            ADD CONSTRAINT pending_email_verifications_valid_purpose
                CHECK (purpose IN ('register', 'change', 'password_change', 'reset'));
    END IF;
END;
$$;
