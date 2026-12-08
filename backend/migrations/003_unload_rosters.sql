-- 卸货班临时保留档候补名单：每次发出的冻结快照（含晚到准入与回读状态）。
CREATE TABLE IF NOT EXISTS unload_rosters (
    run_id uuid PRIMARY KEY REFERENCES runs(id),
    state jsonb NOT NULL CHECK (jsonb_typeof(state) = 'object'),
    status text NOT NULL DEFAULT 'issued' CHECK (status IN ('issued')),
    issued_by uuid REFERENCES users(id),
    issued_at timestamptz NOT NULL DEFAULT now(),
    version integer NOT NULL DEFAULT 1 CHECK (version >= 1),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS unload_rosters_issued_recent
    ON unload_rosters (issued_at DESC, run_id DESC);
