-- Only needed for databases created before ass_answers.resp_hash existed (fresh installs get it from create_all()).
ALTER TABLE ass_answers ADD COLUMN IF NOT EXISTS resp_hash varchar(64);
CREATE EXTENSION IF NOT EXISTS pgcrypto;  -- needs CREATE privilege; or backfill from Python instead
UPDATE ass_answers SET resp_hash = encode(digest(coalesce(response,''), 'sha256'), 'hex') WHERE resp_hash IS NULL;
