from django.db import migrations

INDEXES = {
    'folio_book_title_trgm': 'USING gin (upper(title COLLATE "folio_unicode") gin_trgm_ops)',
    'folio_book_author_trgm': 'USING gin (upper(author COLLATE "folio_unicode") gin_trgm_ops)',
    'folio_book_fts': "USING gin (to_tsvector('simple'::regconfig, coalesce(title, '') || ' ' || coalesce(author, '') || ' ' || coalesce(description, '')))",
}


def install(apps, schema_editor):
    if schema_editor.connection.vendor != 'postgresql':
        return
    schema_editor.execute('CREATE EXTENSION IF NOT EXISTS pg_trgm')
    for name, expression in INDEXES.items():
        schema_editor.execute(f'CREATE INDEX IF NOT EXISTS {name} ON core_book {expression}')


def uninstall(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        for name in INDEXES:
            schema_editor.execute(f'DROP INDEX IF EXISTS {name}')
    # Do not drop a shared PostgreSQL extension.


class Migration(migrations.Migration):
    dependencies = [('core', '0015_discovery_catalogue')]
    operations = [migrations.RunPython(install, uninstall)]
