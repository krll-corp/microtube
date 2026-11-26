CREATE TABLE IF NOT EXISTS users (
    login_hash TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL
);

ALTER TABLE users
    ADD COLUMN IF NOT EXISTS channel_id UUID NOT NULL DEFAULT gen_random_uuid(),
    ADD COLUMN IF NOT EXISTS handle TEXT NOT NULL DEFAULT ('user_' || replace(gen_random_uuid()::text, '-', '')),
    ADD COLUMN IF NOT EXISTS display_name TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS bio TEXT NOT NULL DEFAULT '';

CREATE UNIQUE INDEX IF NOT EXISTS users_channel_id_idx ON users (channel_id);
CREATE UNIQUE INDEX IF NOT EXISTS users_handle_idx ON users (handle);
