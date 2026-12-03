# POL-6 / D-097: CarrierVisit.etd_is_manual. A planner-set ETD wins until
# it is cleared; existing rows stay calculated (default=False). Depends on
# the single minitos_core leaf on main (0052_carriervisit_discharge_list_received_at).


from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('minitos_core', '0052_carriervisit_discharge_list_received_at'),
    ]

    operations = [
        migrations.AddField(
            model_name='carriervisit',
            name='etd_is_manual',
            field=models.BooleanField(default=False, help_text='When true, etd is a planner-set value and save() will not overwrite it.'),
        ),
    ]
