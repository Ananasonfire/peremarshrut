#!/bin/sh
(
set -eu
psql --set=ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\getenv app_password APP_DB_PASSWORD
CREATE ROLE dispatch_app LOGIN PASSWORD :'app_password';
SQL
)
