from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction


READ = {
    "view_book", "view_bookcopy", "view_loan", "view_loanevent", "view_readerprofile",
    "view_finesettlement", "view_copyincident",
}
CIRCULATION = READ | {
    "add_loan", "change_loan", "change_readerprofile", "change_bookcopy", "add_copyincident",
    "add_finesettlement",
}
MANAGEMENT = CIRCULATION | {
    "add_book", "change_book", "add_bookcopy", "add_publisher", "change_publisher", "view_publisher",
    "view_contactmessage", "change_contactmessage", "view_librarysettings", "change_librarysettings",
    "add_librarysettings", "view_catalogueimport", "view_emaildelivery", "change_emaildelivery", "view_jobrun",
    "view_acquisitionrequest", "change_acquisitionrequest",
}
ROLES = {"Folio · Read only": READ, "Folio · Circulation": CIRCULATION, "Folio · Manager": MANAGEMENT}


class Command(BaseCommand):
    help = "Create or update least-privilege library staff groups. Users must also have is_staff enabled."

    @transaction.atomic
    def handle(self, **options):
        for name, codenames in ROLES.items():
            permissions = list(Permission.objects.filter(content_type__app_label="core", codename__in=codenames))
            missing = codenames - {permission.codename for permission in permissions}
            if missing:
                raise CommandError("Apply all migrations first. Missing permissions: " + ", ".join(sorted(missing)))
            group, _created = Group.objects.get_or_create(name=name)
            group.permissions.set(permissions)
            self.stdout.write(f"{name}: {len(permissions)} permissions")
