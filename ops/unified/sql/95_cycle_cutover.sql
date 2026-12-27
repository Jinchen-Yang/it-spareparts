-- D-0085。首次接管前停写并核对旧维修投递。成功后日常重试沿用原业务。
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path TO pg_catalog;
SET LOCAL TIME ZONE 'UTC';
SET LOCAL DateStyle TO ISO, YMD;
SET LOCAL lock_timeout TO '5s';
SET LOCAL ROLE unified_owner;
CREATE TABLE IF NOT EXISTS unified.cycle_cutover (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    checked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    itsp_count bigint NOT NULL,
    shop_count bigint NOT NULL,
    review_sha256 text NOT NULL CHECK (review_sha256 ~ '^[0-9a-f]{64}$')
);
REVOKE ALL ON unified.cycle_cutover FROM PUBLIC;
LOCK TABLE unified.cycle_cutover IN EXCLUSIVE MODE;
SELECT EXISTS (SELECT FROM unified.cycle_cutover) AS already_checked \gset
RESET ROLE;
\if :already_checked
  \echo Cycle cutover already recorded.
\else
  -- 经办人变更也会补入库，即使主站发送开关关闭也需检查两端。
  LOCK TABLE public.maintenance_cycle_sell_intent, shop.cycle_sell_delivery IN SHARE MODE;
  WITH work AS (
      -- 已完成的对端记录也是查重证据。任一端未决时整对参与摘要。
      SELECT coalesce(i.delivery_id, d.delivery_id) AS delivery_id,
             i.state IN ('pending','blocked','delivering') AS itsp_open,
             NOT d.stock_applied AND d.block_code = 'missing_operator' AS shop_open,
             jsonb_build_array(to_jsonb(i), to_jsonb(d)) AS payload
      FROM public.maintenance_cycle_sell_intent i
      FULL JOIN shop.cycle_sell_delivery d ON d.delivery_id = i.delivery_id
      WHERE i.state IN ('pending','blocked','delivering')
         OR (NOT d.stock_applied AND d.block_code = 'missing_operator')
  )
  SELECT count(*) FILTER (WHERE itsp_open) AS itsp_count,
         count(*) FILTER (WHERE shop_open) AS shop_count,
         encode(sha256(convert_to(
            current_database() || '/' || (SELECT oid::text FROM pg_database WHERE datname=current_database())
            || '/' || coalesce(string_agg(
                encode(sha256(convert_to(payload::text, 'UTF8')), 'hex'),
                '' ORDER BY delivery_id), ''), 'UTF8')), 'hex') AS review_sha256
  FROM work \gset

  \set confirmation ''
  \getenv confirmation CYCLE_CUTOVER_CONFIRM
  SELECT (:itsp_count + :shop_count = 0 OR :'confirmation' = :'review_sha256') AS accepted \gset
  \if :accepted
    SET LOCAL ROLE unified_owner;
    INSERT INTO unified.cycle_cutover (itsp_count, shop_count, review_sha256)
        VALUES (:itsp_count, :shop_count, :'review_sha256');
  \else
    SELECT 'ITSP_PENDING=' || :itsp_count || ' SHOP_WAITING=' || :shop_count || ' REVIEW_SHA256=' || :'review_sha256' AS review;
    DO $$ BEGIN RAISE EXCEPTION '首次接管前请核对两端未决维修投递，参见 ops/unified/cutover.md'; END $$;
  \endif
\endif
COMMIT;
