-- psql -XqAt -v ON_ERROR_STOP=1 -f assets.sql。只导出隔离副本的原件引用。
\set ON_ERROR_STOP on
\getenv isolated TEST_UNIFIED_ISOLATED
\if :{?isolated}
\else
  \set isolated 0
\endif
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL search_path TO pg_catalog;
SELECT (:'isolated' = '1'
        AND (current_database() = 'itsp_unified'
             OR current_database() ~* '(^|[_-])(test|dev|sandbox|drill|rehearsal)([_-]|$)')
        AND current_database() !~* '(^|[_-])(prod|production|live)([_-]|$)'
        AND (inet_server_addr() IS NULL OR inet_server_addr() IN ('127.0.0.1'::inet, '::1'::inet))
       ) AS permitted \gset
\if :permitted
\else
  DO $$ BEGIN RAISE EXCEPTION '仅允许本机隔离演练副本'; END $$;
\endif
-- 不能由 sys_import_batch.file_hash 推算原件。批量上传可能仅有组合摘要。
WITH refs(kind, key, digest, octets) AS MATERIALIZED (
    SELECT CASE WHEN storage_path = '/app/data/raw/' || file_hash || '.xlsx'
                THEN 'archive' ELSE 'review' END,
           file_hash || '.xlsx', file_hash::text, NULL::bigint
    FROM public.sys_raw_file
    UNION ALL
    SELECT 'archive', file_hash || '.xlsx', file_hash, NULL
    FROM public.sys_import_job_file
    UNION ALL
    SELECT CASE WHEN storage_provider = 'local' THEN 'business' ELSE 'external' END,
           object_key, sha256, size_bytes
    FROM public.business_file
    UNION ALL
    SELECT 'sidecar', 'collection_evidence/' || left(file_id, 2) || '/' || file_id || '.yml',
           NULL, NULL
    FROM public.business_file
    WHERE storage_provider = 'local' AND starts_with(object_key, 'collection_evidence/')
    UNION ALL
    SELECT 'plan', 'maintenance-collection-plans/' || storage_key, file_sha256, file_size
    FROM public.maintenance_collection_plan_import_batch
    UNION ALL
    SELECT CASE WHEN status = 'processing' THEN 'pending' ELSE 'image' END,
           oss_key, sha256, bytes
    FROM shop.image WHERE status <> 'deleted'
    UNION ALL
    SELECT 'thumb', thumb_key, NULL, NULL FROM shop.image
    WHERE status <> 'deleted' AND thumbnail_status = 'ready'
    UNION ALL
    SELECT CASE WHEN received_at IS NULL THEN 'pending' ELSE 'inbox' END,
           durable_key, sha256, bytes
    FROM shop.image_inbox WHERE status <> 'deleted'
    UNION ALL
    SELECT 'thumb', thumb_key, NULL, NULL FROM shop.image_inbox
    WHERE status <> 'deleted' AND received_at IS NOT NULL AND thumb_key IS NOT NULL
    UNION ALL
    SELECT 'pending', staging_key, NULL, bytes
    FROM shop.upload_session WHERE consumed_at IS NULL AND expires_at > transaction_timestamp()
)
SELECT item FROM (
    SELECT 0 AS last_record, json_build_array(kind, key, digest, octets) AS item FROM refs
    UNION ALL
    SELECT 1, json_build_object('format', 1, 'rows', count(*)) FROM refs
) AS report ORDER BY last_record;
COMMIT;
