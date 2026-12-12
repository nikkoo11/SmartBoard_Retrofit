from itertools import islice

from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def copy_legacy_memberships(apps, schema_editor):
    alias = schema_editor.connection.alias
    profile = apps.get_model('core', 'StudentProfile')
    membership = apps.get_model('core', 'StudentEnrollment')
    pairs = profile.objects.using(alias).exclude(course_id=None).values_list('pk', 'course_id')
    rows = pairs.iterator(chunk_size=1000)
    while batch := list(islice(rows, 1000)):
        membership.objects.using(alias).bulk_create([
            membership(student_id=student, course_id=course) for student, course in batch
        ])


def require_empty_table(apps, schema_editor):
    """Permit schema rollback only when it cannot destroy membership data."""
    membership = apps.get_model('core', 'StudentEnrollment')
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        table = schema_editor.quote_name(membership._meta.db_table)
        cursor.execute(f'LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE')
    if membership.objects.using(connection.alias).exists():
        raise IrreversibleError('Cannot drop a populated student membership table.')


class Migration(migrations.Migration):
    atomic = True
    dependencies = [('core', '0022_course_assigned_professor')]
    operations = [
        migrations.CreateModel(
            name='StudentEnrollment',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('student', models.ForeignKey(to='core.studentprofile', on_delete=models.CASCADE, related_name='enrollments')),
                ('course', models.ForeignKey(to='core.course', on_delete=models.CASCADE, related_name='student_enrollments')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={'constraints': [
                models.UniqueConstraint(fields=['student', 'course'], name='unique_student_course_membership'),
            ]},
        ),
        migrations.RunPython(copy_legacy_memberships, require_empty_table),
    ]
