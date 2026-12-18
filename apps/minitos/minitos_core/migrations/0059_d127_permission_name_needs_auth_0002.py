# D-127 (n-3): "manage.py migrate minitos_core" on its own, on a fresh database.
#
# 0058 adds the permission "Can override the open-work guard on Record work
# complete" (56 characters). An app-label migrate applies auth 0001 (through the
# AUTH_USER_MODEL dependency) but not auth 0002, which widens
# auth_permission.name from 50 to 255 characters, so create_permissions failed
# at the end. 0058 is already applied on the testing server, so it stays as it
# is; this no-op migration only adds the missing dependency.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('auth', '0002_alter_permission_name_max_length'),
        ('minitos_core', '0058_d113_work_complete_override'),
    ]

    operations = []
