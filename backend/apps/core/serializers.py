from rest_framework import serializers
from django.conf import settings
from django.db import transaction
from .models import Course, CourseMeeting, LessonSession, Capture, PdfDocument, CaptureCommand, Notification


class CourseMeetingSerializer(serializers.ModelSerializer):
    weekday_label = serializers.CharField(source='get_weekday_display', read_only=True)
    course_code = serializers.CharField(source='course.code', read_only=True)

    class Meta:
        model = CourseMeeting
        fields = '__all__'

    def validate(self, attrs):
        start = attrs.get('start_time', getattr(self.instance, 'start_time', None))
        end = attrs.get('end_time', getattr(self.instance, 'end_time', None))
        if start and end and end <= start:
            raise serializers.ValidationError({'end_time': 'End time must be after start time.'})
        return attrs


class CourseSerializer(serializers.ModelSerializer):
    assigned_professor_name = serializers.CharField(source='assigned_professor.user.username', read_only=True, default=None)
    session_count = serializers.SerializerMethodField()
    meetings = CourseMeetingSerializer(many=True, read_only=True)

    class Meta:
        model = Course
        fields = '__all__'

    def validate_assigned_professor(self, value):
        if value is not None:
            # Course writes run in a transaction. Keep approval and activity
            # stable from the eligibility check through assignment.
            criteria = Course._meta.get_field('assigned_professor').get_limit_choices_to()
            eligible = type(value).objects.filter(pk=value.pk, **criteria).select_related('user')
            if not list(eligible.select_for_update(of=('self', 'user'))):
                raise serializers.ValidationError('Select an active, approved professor.')
        return value

    def get_session_count(self, obj):
        return obj.sessions.count()


class LessonSessionSerializer(serializers.ModelSerializer):
    ocr_upload_trigger_enabled = serializers.SerializerMethodField()

    def get_ocr_upload_trigger_enabled(self, obj):
        return settings.OCR_UPLOAD_TRIGGER_ENABLED

    course_name = serializers.CharField(source='course.name', read_only=True)
    course_code = serializers.CharField(source='course.code', read_only=True)
    # The owner is set by the server. A value sent by the browser is ignored.
    owner = serializers.PrimaryKeyRelatedField(read_only=True)
    owner_name = serializers.CharField(source='owner.username', read_only=True)
    capture_count = serializers.SerializerMethodField()
    pdf_count = serializers.SerializerMethodField()

    class Meta:
        model = LessonSession
        fields = '__all__'

    def get_capture_count(self, obj):
        return obj.captures.count()

    def get_pdf_count(self, obj):
        return obj.pdfs.count()

    def validate(self, attrs):
        """Allow only one open (draft/capturing) session per course.

        The rule is checked when a session is created, or when an existing
        session changes from a closed status to an open one. Editing the title
        or notes of an already-open session is never blocked.
        The message does not name the other session, because it may belong
        to another teacher.
        """
        open_statuses = LessonSession.OPEN_STATUSES
        creating = self.instance is None
        if not creating and self.instance.status == 'cancelled':
            raise serializers.ValidationError({'detail': 'Cancelled lessons cannot be edited.'})
        if attrs.get('status') == 'cancelled' or any(
            field in self.initial_data for field in ('cancelled_at', 'cancelled_by')
        ):
            raise serializers.ValidationError({'detail': 'Use the confirmed cancellation action.'})
        if attrs.get('status') == 'finalized' and (creating or self.instance.status != 'finalized'):
            raise serializers.ValidationError({'detail': 'Use final PDF generation to finalize a lesson.'})
        course = attrs.get('course') or (self.instance.course if self.instance else None)
        new_status = attrs.get('status', self.instance.status if self.instance else 'draft')
        becoming_open = (
            not creating
            and new_status in open_statuses
            and self.instance.status not in open_statuses
        )
        if course is not None and new_status in open_statuses and (creating or becoming_open):
            others = LessonSession.objects.filter(course=course, status__in=open_statuses)
            if self.instance is not None:
                others = others.exclude(pk=self.instance.pk)
            if others.exists():
                raise serializers.ValidationError({
                    'course': 'An open session already exists for this class. '
                              'Finalize it first.'
                })
        return attrs


class CaptureSerializer(serializers.ModelSerializer):
    session_title = serializers.CharField(source='session.title', read_only=True)
    command_id = serializers.UUIDField(write_only=True, required=False, allow_null=True)
    tab_id = serializers.CharField(write_only=True, required=False, allow_null=True, allow_blank=True)

    def validate_session(self, session):
        if self.instance is not None and session.pk != self.instance.session_id:
            raise serializers.ValidationError('Capture session cannot be changed.')
        return session

    class Meta:
        model = Capture
        fields = '__all__'
        read_only_fields = ['original_extracted_text', 'text_reviewed', 'upload_accepted_at',
                            'cleaned_image', 'clean_ms', 'status', 'ocr_engine', 'error_message',
                            'processed_at', 'capture_command']
        extra_kwargs = {'extracted_text': {'trim_whitespace': False}}

    def create(self, validated_data):
        # command_id and tab_id are not model fields; pop them before save
        validated_data.pop('command_id', None)
        validated_data.pop('tab_id', None)
        return super().create(validated_data)

    @transaction.atomic
    def update(self, instance, validated_data):
        instance = Capture.objects.select_for_update().get(pk=instance.pk)
        if 'extracted_text' in validated_data:
            validated_data['text_reviewed'] = True
            if instance.status == 'failed':
                validated_data['status'] = 'done'
        return super().update(instance, validated_data)


class PdfDocumentSerializer(serializers.ModelSerializer):
    session_title = serializers.CharField(source='session.title', read_only=True)
    course_name = serializers.CharField(source='session.course.name', read_only=True)
    download_url = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = PdfDocument
        fields = [
            'id', 'session', 'capture', 'session_title', 'course_name',
            'download_url', 'created_at',
        ]

    def get_download_url(self, obj):
        request = self.context.get('request')
        if request is None:
            return None
        return request.build_absolute_uri(f'/api/pdfs/{obj.id}/download/')


class NotificationSerializer(serializers.ModelSerializer):
    """Serializer for a user's own notifications.

    Only identity information about the actor is exposed. The recipient is
    never writable through this serializer.
    """
    actor = serializers.PrimaryKeyRelatedField(read_only=True)
    actor_username = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = Notification
        fields = [
            'id', 'actor', 'actor_username', 'verb', 'description',
            'read', 'created_at',
        ]
        read_only_fields = fields

    def get_actor_username(self, obj):
        return obj.actor.username if obj.actor else None
