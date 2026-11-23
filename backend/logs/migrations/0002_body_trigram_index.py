"""PostgreSQL only: trigram index on UPPER(body) for substring search (`icontains`, LogQL `|=`).

`pg_trgm` is a trusted extension since PostgreSQL 13, so the database owner can create it. If the extension cannot
be created (permissions, managed service without it) the migration logs a warning and continues: searches still
work, they just scan the time range. SQLite (dev/tests) skips it.
"""

import logging

from django.db import migrations, transaction

logger = logging.getLogger("warden.logs")

INDEX = "logs_entry_body_trgm"


def create_trigram_index(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "postgresql":
        return
    try:
        with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
            cursor.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
            cursor.execute(
                f"CREATE INDEX IF NOT EXISTS {INDEX} ON logs_logentry USING gin ((UPPER(body)) gin_trgm_ops)"
            )
    except Exception as exc:  # noqa: BLE001 - optional optimization
        logger.warning("logs: trigram index not created (%s); substring search will scan the time range", exc)


def drop_trigram_index(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"DROP INDEX IF EXISTS {INDEX}")


class Migration(migrations.Migration):
    dependencies = [("logs", "0001_initial")]

    operations = [migrations.RunPython(create_trigram_index, drop_trigram_index, elidable=False)]
