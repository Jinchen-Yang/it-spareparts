#!/bin/sh
set -eu
# psql 的字符串参数引用处理口令；脚本不打印环境或连接串。
psql --username "$POSTGRES_USER" --dbname postgres --set=ON_ERROR_STOP=1 \
  --set=meta_password="$NOCODB_META_PASSWORD" \
  --set=owner_password="$NOCODB_PROJECTION_OWNER_PASSWORD" \
  --set=editor_password="$NOCODB_PROJECTION_EDITOR_PASSWORD" <<'SQL'
CREATE ROLE nocodb_meta LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'meta_password';
CREATE ROLE projection_owner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'owner_password';
CREATE ROLE projection_editor LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'editor_password';
CREATE DATABASE shop_nocodb_meta OWNER nocodb_meta;
CREATE DATABASE shop_nocodb_projection OWNER projection_owner;
REVOKE ALL ON DATABASE shop_nocodb_meta FROM PUBLIC;
GRANT CONNECT ON DATABASE shop_nocodb_meta TO nocodb_meta;
REVOKE ALL ON DATABASE shop_nocodb_projection FROM PUBLIC;
GRANT CONNECT ON DATABASE shop_nocodb_projection TO projection_owner, projection_editor;
\connect shop_nocodb_projection
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
SQL
