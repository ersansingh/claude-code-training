-- Implements: T-105, T-108, T-116, T-120, FR-ING-01, FR-DQ-07, SC-23, SC-24, NFR-01, NFR-05
-- Forward only. Columns are widened, tables added and grants added.

-- AWS DMS numbers a change with AR_H_CHANGE_SEQ, a number of up to 35 digits.
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['sale_line', 'return_line', 'stock_level', 'order_line', 'product', 'store',
                             'supplier', 'supplier_offer', 'crosswalk', 'daily_sales'] LOOP
        EXECUTE format(
            'ALTER TABLE curated.%I ALTER COLUMN source_position TYPE numeric(38, 0), '
            'ALTER COLUMN closed_by_position TYPE numeric(38, 0)', t);
    END LOOP;
END $$;

-- Objects already read, so a cycle decides from the listing instead of downloading the file again.
CREATE TABLE ops.raw_seen (
    object_key text PRIMARY KEY, version_tag text NOT NULL, scope text NOT NULL, sha256 text NOT NULL);
CREATE INDEX raw_seen_prefix ON ops.raw_seen (object_key text_pattern_ops);

-- Dates and stores covered by a fact table, written with each publication.
CREATE TABLE ops.coverage (
    table_name text NOT NULL, publish_id bigint NOT NULL, first_date date, last_date date,
    store_ids text[] NOT NULL DEFAULT '{}', PRIMARY KEY (table_name, publish_id));

GRANT SELECT, INSERT, UPDATE ON ops.raw_seen, ops.coverage TO ma_worker;
GRANT SELECT ON ops.coverage TO ma_web, ma_retention;

-- The discard command records who asked and who approved.
GRANT INSERT ON audit.review_action TO ma_worker;

-- Feedback is append-only. A delete that cascades from a removed answer runs as the table owner,
-- at trigger depth 2, and stays allowed; the answer's own trigger has already checked the role.
CREATE FUNCTION audit.refuse_feedback_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' AND (pg_trigger_depth() > 1 OR pg_has_role(current_user, 'ma_retention', 'MEMBER')) THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'audit records cannot be changed';
END $$;
CREATE TRIGGER refuse_change BEFORE UPDATE OR DELETE ON audit.feedback
    FOR EACH ROW EXECUTE FUNCTION audit.refuse_feedback_change();
