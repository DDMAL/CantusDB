# PostgreSQL configuration

`client_connection_check_interval = '5s'` lets PostgreSQL check for closed client
connections while queries run, so it can stop abandoned work. Connected queries
can run longer than five seconds.

**Configuration changes need an image rebuild and container recreation.**
`postgresql.conf` is copied into the image at `/etc/postgresql/postgresql.conf`.
Restarting the existing container keeps the old file. Use the normal deployment
process and preserve the database volume.

**Emergency overrides survive deployment.** `ALTER SYSTEM SET` writes to
`postgresql.auto.conf` in the database volume. Its values override the repository
file even after rebuilding the image and recreating the container.

If an emergency override exists, record its value first. After deploying the new
image, verify that `/etc/postgresql/postgresql.conf` contains the intended `5s`
setting before removing that override:

```sql
ALTER SYSTEM RESET client_connection_check_interval;
SELECT pg_reload_conf();
```

Then verify the value and its source from a fresh database connection:

```sql
SELECT setting, unit, sourcefile
FROM pg_settings
WHERE name = 'client_connection_check_interval';
```

Expect `5000`, `ms`, and `/etc/postgresql/postgresql.conf`. Investigate a different
value or source before considering the configuration update complete.

## Upgrading a local database from PostgreSQL 14 to 17

The image is `postgres:17.12-alpine3.24`. A 17 server can't read 14's data files, so 17 uses a
new volume, `postgres17_data`, and your 14 data stays in the old `postgres_data` volume. Move it
with a dump and restore:

1. **Before pulling this change** (or with the previous commit checked out), with the stack up,
   dump the 14 database:

   ```bash
   docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > cantusdb.dump
   ```

2. Pull the change. Your own `docker-compose.yml` isn't in git: if it's a copy of
   `docker-compose-development.yml`, rename `postgres_data` to `postgres17_data` in it too (the
   volume line and the `volumes:` list). Then rebuild and start; Postgres 17 starts on the new,
   empty volume:

   ```bash
   docker compose down
   docker compose up -d --build
   ```

3. Restore the dump, then refresh the planner statistics (a dump doesn't carry them):

   ```bash
   docker compose exec -T postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --exit-on-error' < cantusdb.dump
   docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c ANALYZE'
   ```

   Don't run `migrate` first: the dump already has the tables. Afterwards `migrate` should have
   nothing to apply.

**Rolling back:** check out the commit before this change and run `docker compose up -d --build`.
That uses the 14 image and the untouched `postgres_data` volume again.

Once you're happy on 17, the old volume can go: `docker volume ls` shows it as
`<project>_postgres_data`; remove it with `docker volume rm`.

Staging and production are upgraded with the steps in the ansible repository's README.
