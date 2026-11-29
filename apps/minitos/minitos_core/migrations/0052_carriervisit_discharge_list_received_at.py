# Demo screens (D-031, TCL-demo-screens): CarrierVisit.discharge_list_received_at,
# the time the terminal received the vessel call's discharge list. Nullable, no
# data migration: existing visits show '-' (MISSING_VALUE) until a value is set (the import_v1
# seed sets one). Depends on the single minitos_core leaf on main
# (0051_bl53a_snapshot_lane_codes, #67).

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('minitos_core', '0051_bl53a_snapshot_lane_codes'),
    ]

    operations = [
        migrations.AddField(
            model_name='carriervisit',
            name='discharge_list_received_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
