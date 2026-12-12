from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('core', '0021_checkpoint1_capture_ocr_foundation')]
    operations = [
        migrations.AddField(
            model_name='course', name='assigned_professor',
            field=models.ForeignKey(
                to='core.teacherprofile', null=True, blank=True, on_delete=models.SET_NULL,
                related_name='managed_classes', limit_choices_to={
                    'approval_status': 'approved', 'user__is_active': True,
                    'user__is_superuser': False, 'user__student_profile__isnull': True,
                },
            ),
        ),
    ]
