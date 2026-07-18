CREATE TABLE schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL
) STRICT;

CREATE TABLE profile_settings (
    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
    timezone TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE meals (
    id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    request_fingerprint TEXT NOT NULL,
    local_date TEXT NOT NULL,
    local_time TEXT,
    occurred_at_utc TEXT,
    timezone TEXT NOT NULL,
    meal_type TEXT NOT NULL CHECK (meal_type IN ('breakfast','lunch','dinner','snack','other')),
    meal_label TEXT,
    estimated_total_calories INTEGER NOT NULL CHECK (estimated_total_calories >= 0),
    estimated_total_protein_mg INTEGER NOT NULL CHECK (estimated_total_protein_mg >= 0),
    estimated_total_carbohydrate_mg INTEGER CHECK (estimated_total_carbohydrate_mg >= 0),
    estimated_total_fat_mg INTEGER CHECK (estimated_total_fat_mg >= 0),
    estimated_total_fiber_mg INTEGER CHECK (estimated_total_fiber_mg >= 0),
    estimated_total_sugar_mg INTEGER CHECK (estimated_total_sugar_mg >= 0),
    estimated_total_sodium_mg INTEGER CHECK (estimated_total_sodium_mg >= 0),
    confidence TEXT NOT NULL CHECK (confidence IN ('low','medium','high')),
    raw_text TEXT NOT NULL CHECK (length(trim(raw_text)) > 0),
    notes TEXT,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT
) STRICT;

CREATE TABLE meal_items (
    id TEXT PRIMARY KEY,
    meal_id TEXT NOT NULL REFERENCES meals(id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK (position >= 0),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    quantity TEXT NOT NULL CHECK (length(trim(quantity)) > 0),
    estimated_calories INTEGER NOT NULL CHECK (estimated_calories >= 0),
    estimated_protein_mg INTEGER NOT NULL CHECK (estimated_protein_mg >= 0),
    confidence TEXT NOT NULL CHECK (confidence IN ('low','medium','high')),
    notes TEXT,
    UNIQUE (meal_id, position)
) STRICT;

CREATE TABLE meal_revisions (
    meal_id TEXT NOT NULL REFERENCES meals(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    action TEXT NOT NULL CHECK (action IN ('created','updated','deleted','restored')),
    snapshot_json TEXT NOT NULL CHECK (json_valid(snapshot_json)),
    changed_at TEXT NOT NULL,
    PRIMARY KEY (meal_id, revision)
) STRICT;

CREATE TABLE goal_history (
    effective_from_date TEXT PRIMARY KEY,
    daily_calorie_target INTEGER NOT NULL CHECK (daily_calorie_target > 0),
    daily_protein_target_mg INTEGER NOT NULL CHECK (daily_protein_target_mg > 0),
    created_at TEXT NOT NULL
) STRICT;

CREATE INDEX idx_meals_active_date ON meals(deleted_at, local_date);
CREATE INDEX idx_meals_type_date ON meals(meal_type, local_date);
CREATE INDEX idx_revisions_meal ON meal_revisions(meal_id, revision DESC);
