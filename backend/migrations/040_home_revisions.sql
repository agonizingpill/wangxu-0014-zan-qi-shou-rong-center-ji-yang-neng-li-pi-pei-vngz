-- 家庭改档（能力下调）版本链与既有承诺去向。
-- 每次有效改档追加一个不可变版本；重试同一改档（幂等键或同目标状态）不得重复生成版本。

CREATE TABLE home_profile_versions (
    id bigint PRIMARY KEY GENERATED ALWAYS AS IDENTITY,
    home text NOT NULL REFERENCES foster_homes(code),
    version integer NOT NULL CHECK (version >= 1),
    max_weight_kg double precision NOT NULL CHECK (max_weight_kg > 0),
    quiet_days integer NOT NULL CHECK (quiet_days >= 0 AND quiet_days <= 45),
    isolation_room boolean NOT NULL,
    capacity integer NOT NULL CHECK (capacity BETWEEN 1 AND 8),
    reason text CHECK (reason IS NULL OR char_length(reason) <= 300),
    actor text NOT NULL,
    request_id text,
    idempotency_key text,
    fingerprint text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT home_profile_versions_home_version_uniq UNIQUE (home, version),
    CONSTRAINT home_profile_versions_home_idem_uniq UNIQUE (home, idempotency_key)
);

CREATE INDEX home_profile_versions_home_version_idx
    ON home_profile_versions(home, version DESC);

-- 改档后协调员可以释放“已确认但未交接”的旧承诺，因此补充 cancelled 终态。
ALTER TABLE placements DROP CONSTRAINT IF EXISTS placements_status_check;
ALTER TABLE placements
    ADD CONSTRAINT placements_status_check
    CHECK (status IN ('offered','accepted','handed_over','declined','returned','cancelled'));

-- 每条邀约/适配记录都带明确去向：当前目的地家庭、承诺处置状态与所依据的改档版本。
ALTER TABLE placements ADD COLUMN IF NOT EXISTS destination_home text REFERENCES foster_homes(code);
ALTER TABLE placements ADD COLUMN IF NOT EXISTS commitment_state text NOT NULL DEFAULT 'active'
    CHECK (commitment_state IN ('active','grandfathered','released'));
ALTER TABLE placements ADD COLUMN IF NOT EXISTS home_version integer;
ALTER TABLE placements ADD COLUMN IF NOT EXISTS resolution_note text;
ALTER TABLE placements ADD COLUMN IF NOT EXISTS resolved_at timestamptz;

CREATE INDEX IF NOT EXISTS placements_destination_idx ON placements(destination_home);
CREATE INDEX IF NOT EXISTS placements_commitment_state_idx ON placements(home, commitment_state);
