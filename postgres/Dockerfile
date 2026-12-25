FROM postgres:17.12-alpine3.24
COPY postgresql.conf /etc/postgresql/postgresql.conf
COPY postgres_backup.sh /usr/local/bin/postgres_backup.sh
RUN chmod +x /usr/local/bin/postgres_backup.sh
