from django.db import migrations, models
from django.db.models import Exists, OuterRef
from django.db.models.expressions import RawSQL

RANDOM_PUBLIC_CODE = RawSQL(
    " || ".join(
        ["substr('23456789BCDFGHJKMNPQRSTVWXZ', 1 + floor(random() * 27)::int, 1)"] * 6
    ),
    (),
)


def replace_duplicate_codes(apps, schema_editor):
    UserProfile = apps.get_model("user_profile", "UserProfile")
    duplicates = UserProfile.objects.filter(
        Exists(
            UserProfile.objects.filter(
                public_code=OuterRef("public_code"), pk__lt=OuterRef("pk")
            )
        )
    )
    while duplicates.update(public_code=RANDOM_PUBLIC_CODE):
        pass
    schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


class Migration(migrations.Migration):

    dependencies = [
        ("user_profile", "0014_remove_userprofile_commitment_from_state"),
    ]

    operations = [
        migrations.AddField(
            model_name="userprofile",
            name="public_code",
            field=models.CharField(
                db_default=RANDOM_PUBLIC_CODE, editable=False, max_length=6
            ),
        ),
        migrations.RunPython(replace_duplicate_codes, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="userprofile",
            name="public_code",
            field=models.CharField(
                db_default=RANDOM_PUBLIC_CODE,
                editable=False,
                max_length=6,
                unique=True,
            ),
        ),
    ]
