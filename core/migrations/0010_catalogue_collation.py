from django.db import migrations


def create_collation(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    priorities = ("pg_unicode_fast", "und-x-icu", "C.utf8", "C.UTF-8", "default")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT collname FROM pg_collation WHERE collname IN %s AND pg_collation_is_visible(oid)",
            [priorities],
        )
        present = {name for (name,) in cursor.fetchall()}
    source = next(name for name in priorities if name in present)
    schema_editor.execute('CREATE COLLATION "folio_unicode" FROM ' + schema_editor.quote_name(source))


def drop_collation(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute('DROP COLLATION "folio_unicode"')


class Migration(migrations.Migration):
    dependencies = [("core", "0009_reader_reminders")]
    operations = [migrations.RunPython(create_collation, drop_collation)]
