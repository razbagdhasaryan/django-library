from django.apps import AppConfig
from django.db.backends.signals import connection_created


def install_casefold(sender, connection, **kwargs):
    if connection.vendor == "sqlite":
        connection.connection.create_function(
            "folio_casefold", 1, lambda value: value.casefold() if value else "", deterministic=True
        )


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"

    def ready(self):
        connection_created.connect(install_casefold, dispatch_uid="folio.casefold")
        from . import production_checks  # noqa: F401
