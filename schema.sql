-- posts.db schema (DESIGN.md §6). posts.db is a derived file: scripts/build_db.py deletes
-- and rebuilds it from the text sources in data/, so editing it by hand is pointless.
-- Ideas, experiments and beliefs are added in build steps 4–5.

-- One row per idea that was shot. Packaging is the same on both platforms, so it lives here.
CREATE TABLE videos (
    id            TEXT PRIMARY KEY,      -- "<posted_date>-<slug>", stable across rebuilds
    concept       TEXT NOT NULL,         -- short human title
    format        TEXT NOT NULL,         -- performance | sketch | relatable | educational | other
    slot          TEXT,                  -- performance | funny | extra | NULL
    era           TEXT NOT NULL,         -- early | current
    tags          TEXT NOT NULL DEFAULT '[]',   -- JSON array
    characters    TEXT NOT NULL DEFAULT '[]',   -- JSON array
    hook          TEXT,
    length_s      REAL,
    caption       TEXT,
    hashtags      TEXT NOT NULL DEFAULT '[]',   -- JSON array, parsed from caption
    seed_comment  TEXT,
    effort_hours  REAL,
    self_rating   REAL CHECK (self_rating BETWEEN 1 AND 10),  -- out of 10, halves allowed
    notes         TEXT
);

-- One row per video per platform.
CREATE TABLE platform_posts (
    id                 INTEGER PRIMARY KEY,
    video_id           TEXT NOT NULL REFERENCES videos(id),
    platform           TEXT NOT NULL CHECK (platform IN ('ig', 'tiktok')),
    platform_media_id  TEXT,             -- NULL for manually entered TikTok posts
    posted_at          TEXT,             -- ISO 8601 UTC (or a bare date if only that is known)
    permalink          TEXT,
    media_product_type TEXT,             -- REELS | FEED (IG only)
    legacy_title       TEXT,             -- the row name in the old IG table, if matched
    match_confidence   TEXT,
    UNIQUE (video_id, platform)
);

-- Many per platform post. Every metric is nullable: NULL means "unknown", never 0.
CREATE TABLE snapshots (
    id                INTEGER PRIMARY KEY,
    platform_post_id  INTEGER NOT NULL REFERENCES platform_posts(id),
    collected_at      TEXT,              -- NULL when the collection date is unknown
    age_hours         REAL,              -- collected_at − posted_at
    kind              TEXT NOT NULL CHECK (kind IN ('d2', 'd7', 'd30', 'lifetime', 'legacy')),
    source            TEXT NOT NULL CHECK (source IN ('api', 'manual', 'legacy_table')),
    source_file       TEXT NOT NULL,     -- which file in data/ this came from (traceability)
    views             INTEGER,
    reach             INTEGER,
    avg_watch_s       REAL,
    skip_rate         REAL,              -- percent, as Meta reports it
    shares            INTEGER,
    saves             INTEGER,
    comments          INTEGER,
    likes             INTEGER,
    follows           INTEGER,
    reposts           INTEGER,           -- only in the legacy table
    total_interactions INTEGER,
    rounded           INTEGER NOT NULL DEFAULT 0  -- 1 if any value came from a string like "267k"
);

CREATE INDEX snapshots_post ON snapshots (platform_post_id, kind);
