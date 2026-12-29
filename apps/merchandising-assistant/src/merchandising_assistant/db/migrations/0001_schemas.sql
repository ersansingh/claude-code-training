-- Implements: T-104, T-116, T-120, SC-23, SC-24, ADR-05
CREATE SCHEMA IF NOT EXISTS ops;
CREATE SCHEMA staged;
CREATE SCHEMA quarantine;
CREATE SCHEMA subject;
CREATE SCHEMA curated;
CREATE SCHEMA lineage;
CREATE SCHEMA audit;
CREATE SCHEMA web;

CREATE SEQUENCE ops.publish_id_seq;
CREATE TABLE ops.raw_object (
    scope text NOT NULL, sha256 text NOT NULL, object_key text NOT NULL, sequence bigint GENERATED ALWAYS AS IDENTITY,
    registered_at timestamptz NOT NULL, processed boolean NOT NULL DEFAULT false, PRIMARY KEY (scope, sha256));
CREATE TABLE ops.run (
    run_id text PRIMARY KEY, dataset text NOT NULL, status text NOT NULL, reason text,
    started_at timestamptz NOT NULL, finished_at timestamptz);
CREATE TABLE ops.publication (
    publish_id bigint PRIMARY KEY, dataset text NOT NULL, run_id text NOT NULL, raw_object_id text NOT NULL,
    as_of timestamptz NOT NULL, published_at timestamptz NOT NULL, rows_changed integer NOT NULL,
    rows_received integer NOT NULL);
CREATE INDEX publication_latest ON ops.publication (dataset, publish_id DESC);
CREATE TABLE ops.watermark (dataset text PRIMARY KEY, as_of timestamptz NOT NULL);
CREATE TABLE ops.gate_result (
    run_id text NOT NULL, dataset text NOT NULL, check_name text NOT NULL, passed boolean NOT NULL,
    blocking boolean NOT NULL, failed_count integer NOT NULL DEFAULT 0, note text NOT NULL DEFAULT '',
    PRIMARY KEY (run_id, check_name));
CREATE TABLE ops.blocked_load (
    load_id text PRIMARY KEY, dataset text NOT NULL, status text NOT NULL, body jsonb NOT NULL);
CREATE TABLE ops.backfill (
    backfill_id text PRIMARY KEY, dataset text NOT NULL, date_from date NOT NULL, date_to date NOT NULL,
    status text NOT NULL, requested_by text NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE ops.work_request (
    request_id text PRIMARY KEY, kind text NOT NULL, target_id text NOT NULL, requested_by text NOT NULL,
    status text NOT NULL DEFAULT 'pending', created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE staged.row (
    run_id text NOT NULL, dataset text NOT NULL, row_no integer NOT NULL, payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (run_id, row_no));

CREATE TABLE quarantine.item (
    item_id text PRIMARY KEY, dataset text NOT NULL, kind text NOT NULL, status text NOT NULL,
    body jsonb NOT NULL, created_at timestamptz NOT NULL);
CREATE INDEX item_open ON quarantine.item (status, dataset);
CREATE TABLE quarantine.correction (
    item_id text NOT NULL REFERENCES quarantine.item, correction_version integer NOT NULL,
    values_json jsonb NOT NULL, reason text NOT NULL, actor text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (item_id, correction_version));
CREATE TABLE quarantine.match_queue (
    match_id text PRIMARY KEY, status text NOT NULL, body jsonb NOT NULL);

CREATE TABLE subject.subject_index (
    subject_hash text NOT NULL, raw_object_id text NOT NULL, PRIMARY KEY (subject_hash, raw_object_id));

-- Facts are partitioned by event month. Markers left by deletes of unseen keys have no date
-- and land in the default partition.
CREATE TABLE curated.sale_line (
    sale_id text NOT NULL, line_no integer NOT NULL, store_id text, product_id text,
    quantity numeric(18, 3), net_amount numeric(18, 2), event_date date,
    source_position bigint NOT NULL, valid_from_publish bigint NOT NULL, valid_to_publish bigint,
    closed_by_position bigint, raw_object_id text NOT NULL, raw_row_no integer NOT NULL) PARTITION BY RANGE (event_date);
CREATE TABLE curated.sale_line_default PARTITION OF curated.sale_line DEFAULT;
CREATE INDEX sale_line_key ON curated.sale_line (sale_id, line_no, valid_from_publish);
CREATE INDEX sale_line_period ON curated.sale_line (event_date, store_id);
CREATE TABLE curated.return_line (
    return_id text NOT NULL, line_no integer NOT NULL, original_sale_id text, store_id text,
    product_id text, quantity numeric(18, 3), refund_amount numeric(18, 2), event_date date,
    source_position bigint NOT NULL, valid_from_publish bigint NOT NULL, valid_to_publish bigint,
    closed_by_position bigint, raw_object_id text NOT NULL, raw_row_no integer NOT NULL) PARTITION BY RANGE (event_date);
CREATE TABLE curated.return_line_default PARTITION OF curated.return_line DEFAULT;
CREATE INDEX return_line_key ON curated.return_line (return_id, line_no, valid_from_publish);
CREATE INDEX return_line_period ON curated.return_line (event_date, store_id);
-- Seven years of months: 2 years of history, 3 years of retention and headroom.
DO $$
DECLARE month_start date; fact text;
BEGIN
    FOR month_start IN SELECT generate_series(date '2023-01-01', date '2029-12-01', interval '1 month')::date LOOP
        FOREACH fact IN ARRAY ARRAY['sale_line', 'return_line'] LOOP
            EXECUTE format(
                'CREATE TABLE curated.%I PARTITION OF curated.%I FOR VALUES FROM (%L) TO (%L)',
                fact || '_' || to_char(month_start, 'YYYY_MM'), fact,
                month_start, (month_start + interval '1 month')::date);
        END LOOP;
    END LOOP;
END $$;
CREATE TABLE curated.stock_level (
    store_id text NOT NULL, product_id text NOT NULL, quantity numeric(18, 3),
    source_position bigint NOT NULL, valid_from_publish bigint NOT NULL, valid_to_publish bigint,
    closed_by_position bigint, raw_object_id text NOT NULL, raw_row_no integer NOT NULL);
CREATE INDEX stock_level_key ON curated.stock_level (store_id, product_id, valid_from_publish);
CREATE TABLE curated.order_line (
    order_id text NOT NULL, line_no integer NOT NULL, supplier_id text, product_id text,
    quantity numeric(18, 3), event_date date,
    source_position bigint NOT NULL, valid_from_publish bigint NOT NULL, valid_to_publish bigint,
    closed_by_position bigint, raw_object_id text NOT NULL, raw_row_no integer NOT NULL);
CREATE INDEX order_line_key ON curated.order_line (order_id, line_no, valid_from_publish);
CREATE TABLE curated.product (
    product_id text NOT NULL, gtin text, description text, brand text,
    source_position bigint NOT NULL, valid_from_publish bigint NOT NULL, valid_to_publish bigint,
    closed_by_position bigint, raw_object_id text NOT NULL, raw_row_no integer NOT NULL);
CREATE INDEX product_key ON curated.product (product_id, valid_from_publish);
CREATE TABLE curated.store (
    store_id text NOT NULL, pos_code text, name text, timezone text,
    source_position bigint NOT NULL, valid_from_publish bigint NOT NULL, valid_to_publish bigint,
    closed_by_position bigint, raw_object_id text NOT NULL, raw_row_no integer NOT NULL);
CREATE INDEX store_key ON curated.store (store_id, valid_from_publish);
CREATE TABLE curated.supplier (
    supplier_id text NOT NULL, name text,
    source_position bigint NOT NULL, valid_from_publish bigint NOT NULL, valid_to_publish bigint,
    closed_by_position bigint, raw_object_id text NOT NULL, raw_row_no integer NOT NULL);
CREATE INDEX supplier_key ON curated.supplier (supplier_id, valid_from_publish);
CREATE TABLE curated.supplier_offer (
    supplier_id text NOT NULL, product_id text NOT NULL, unit_cost numeric(18, 2),
    available_quantity numeric(18, 3), lead_time_days integer,
    source_position bigint NOT NULL, valid_from_publish bigint NOT NULL, valid_to_publish bigint,
    closed_by_position bigint, raw_object_id text NOT NULL, raw_row_no integer NOT NULL);
CREATE INDEX supplier_offer_key ON curated.supplier_offer (supplier_id, product_id, valid_from_publish);
CREATE TABLE curated.crosswalk (
    entity_type text NOT NULL, source_id text NOT NULL, canonical_id text,
    source_position bigint NOT NULL, valid_from_publish bigint NOT NULL, valid_to_publish bigint,
    closed_by_position bigint, raw_object_id text NOT NULL, raw_row_no integer NOT NULL);
CREATE INDEX crosswalk_key ON curated.crosswalk (entity_type, source_id, valid_from_publish);
CREATE TABLE curated.daily_sales (
    event_date date NOT NULL, store_id text NOT NULL, product_id text NOT NULL,
    gross_sales numeric(18, 2), refunds numeric(18, 2), net_sales numeric(18, 2),
    units_sold numeric(18, 3), units_returned numeric(18, 3),
    source_position bigint NOT NULL, valid_from_publish bigint NOT NULL, valid_to_publish bigint,
    closed_by_position bigint, raw_object_id text NOT NULL, raw_row_no integer NOT NULL);
CREATE INDEX daily_sales_key ON curated.daily_sales (event_date, store_id, product_id, valid_from_publish);

CREATE TABLE lineage.column_lineage (
    target_column text NOT NULL, source_columns text[] NOT NULL, transformation text NOT NULL,
    PRIMARY KEY (target_column, source_columns, transformation));

CREATE TABLE audit.answer (
    answer_id text PRIMARY KEY, user_subject text NOT NULL, created_at timestamptz NOT NULL,
    outcome text NOT NULL, cost_usd numeric(12, 6) NOT NULL, record jsonb NOT NULL);
CREATE TABLE audit.feedback (
    answer_id text PRIMARY KEY REFERENCES audit.answer ON DELETE CASCADE, wrong boolean NOT NULL,
    comment text, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE audit.access_denial (
    denial_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, user_subject text NOT NULL,
    operation text NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE audit.deletion_request (
    request_id text PRIMARY KEY, subject_hash text NOT NULL, requested_by text NOT NULL,
    approved_by text, created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (approved_by IS NULL OR approved_by <> requested_by));
CREATE TABLE audit.review_action (
    action_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, actor text NOT NULL, action text NOT NULL,
    target_id text NOT NULL, reason text NOT NULL, detail jsonb NOT NULL, created_at timestamptz NOT NULL);

CREATE TABLE web.session (session_id text PRIMARY KEY, user_subject text NOT NULL, expires_at timestamptz NOT NULL);
CREATE TABLE web.rate_counter (
    subject text NOT NULL, kind text NOT NULL, window_start timestamptz NOT NULL, used integer NOT NULL,
    PRIMARY KEY (subject, kind, window_start));
