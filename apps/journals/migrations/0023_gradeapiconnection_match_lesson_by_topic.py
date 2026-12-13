# Schema matches Django 5.1.15 (requirements.txt); verified by makemigrations --check.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('journals', '0022_migrate_legacy_service_connections'),
    ]

    operations = [
        migrations.AddField(
            model_name='gradeapiconnection',
            name='match_lesson_by_topic',
            field=models.BooleanField(default=False, verbose_name='Шукати урок за назвою роботи, якщо на дату немає точного уроку'),
        ),
    ]
