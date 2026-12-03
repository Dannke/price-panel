-- 03.12.2026. Датированные партии фиксируют происхождение и состав выборки.
-- Снимок исходных участников делается явно при применении первой партии в категории.
CREATE TABLE panel_batches_v1 (
    batch_id text PRIMARY KEY,
    marketplace text NOT NULL REFERENCES marketplaces (code),
    category text NOT NULL,
    entered_on date NOT NULL,
    original boolean NOT NULL,
    reason text NOT NULL,
    parameters jsonb NOT NULL,
    payload_sha256 text,
    captured_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (batch_id, marketplace),
    CHECK (original = (payload_sha256 IS NULL))
);

CREATE UNIQUE INDEX panel_original_batch_v1 ON panel_batches_v1 (marketplace, category)
    WHERE original;

CREATE TABLE panel_batch_members_v1 (
    batch_id text NOT NULL,
    marketplace text NOT NULL,
    sku text NOT NULL,
    sampling_group text NOT NULL CHECK (sampling_group IN ('top', 'tail_random')),
    entered_on date NOT NULL,
    exited_on date,
    PRIMARY KEY (marketplace, sku),
    FOREIGN KEY (batch_id, marketplace) REFERENCES panel_batches_v1 (batch_id, marketplace),
    FOREIGN KEY (marketplace, sku) REFERENCES sku_panel (marketplace, sku),
    CHECK (exited_on IS NULL OR exited_on >= entered_on)
);

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'analyst') THEN
        GRANT SELECT ON panel_batches_v1, panel_batch_members_v1 TO analyst;
    END IF;
END $$;
