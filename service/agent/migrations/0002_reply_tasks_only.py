from django.db import migrations, models


def delete_order_tasks(apps, schema_editor):
    AgentTask = apps.get_model("agent", "AgentTask")
    AgentTask.objects.exclude(kind="reply").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("agent", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(delete_order_tasks, migrations.RunPython.noop),
        migrations.RemoveConstraint(
            model_name="agenttask",
            name="unique_phase_agent_task",
        ),
        migrations.AlterField(
            model_name="agenttask",
            name="kind",
            field=models.CharField(choices=[("reply", "Reply")], max_length=20),
        ),
    ]
