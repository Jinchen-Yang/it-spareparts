-- 只供业务方在备份恢复出的旧库建立迁移读者；不要由应用或云 agent 执行。
-- 角色名称固定示例，不含口令；密码通过 psql 的 \password 交互设置。
-- 旧库应恢复在隔离迁移机器；若改真实旧库角色需业务方当次授权。
CREATE ROLE shop_next_migration_reader LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;
ALTER ROLE shop_next_migration_reader SET default_transaction_read_only = on;
GRANT USAGE ON SCHEMA public TO shop_next_migration_reader;
GRANT SELECT ON public.alembic_version, public.catalog_part,
    public.merch_part_media, public.merch_part_media_meta,
    public.platform_stored_file, public.dossier_part_account
    TO shop_next_migration_reader;
-- 再按实际旧库名授予 CONNECT，不要授予其他表或 schema 的写权限。
