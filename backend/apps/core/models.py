import uuid
from datetime import timedelta
from django.conf import settings
from django.db import models
from django.db.models.functions import Coalesce
from django.dispatch import receiver


class GoogleIdentity(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    issuer = models.CharField(max_length=64)
    subject = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['issuer', 'subject'], name='google_identity_subject'),
            models.UniqueConstraint(fields=['user', 'issuer'], name='google_identity_user'),
        ]


class GoogleAuthTransaction(models.Model):
    state_digest = models.CharField(primary_key=True, max_length=64)
    session_digest = models.CharField(max_length=64)
    purpose = models.CharField(max_length=8)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.CASCADE)
    nonce = models.CharField(max_length=96)
    verifier = models.CharField(max_length=96)
    expires_at = models.DateTimeField(db_index=True)

class Course(models.Model):
    assigned_professor = models.ForeignKey(
        'TeacherProfile', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='managed_classes', limit_choices_to={
            'approval_status': 'approved', 'user__is_active': True,
            'user__is_superuser': False, 'user__student_profile__isnull': True,
        },
    )
    code = models.CharField(max_length=50)
    name = models.CharField(max_length=200)
    year_level = models.CharField(max_length=50, blank=True, default='')
    section = models.CharField(max_length=100, blank=True)
    schedule = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.code} - {self.name}'


class CourseMeeting(models.Model):
    """One weekly class time, for example DSP on Monday 07:00-08:00.

    A course can have many meetings (for example Monday and Tuesday).
    weekday follows Python: Monday = 0 ... Sunday = 6.
    """
    WEEKDAY_CHOICES = [
        (0, 'Monday'),
        (1, 'Tuesday'),
        (2, 'Wednesday'),
        (3, 'Thursday'),
        (4, 'Friday'),
        (5, 'Saturday'),
        (6, 'Sunday'),
    ]
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='meetings')
    weekday = models.PositiveSmallIntegerField(choices=WEEKDAY_CHOICES)
    start_time = models.TimeField()
    end_time = models.TimeField()
    room = models.CharField(max_length=50, blank=True)

    class Meta:
        ordering = ['weekday', 'start_time']

    def __str__(self):
        return f'{self.course.code} {self.get_weekday_display()} {self.start_time:%H:%M}-{self.end_time:%H:%M}'


class LessonSession(models.Model):
    STATUS_CHOICES = [
        ('draft', 'Draft'),
        ('capturing', 'Capturing'),
        ('processing', 'Processing'),
        ('finalized', 'Finalized'),
        ('cancelled', 'Cancelled'),
    ]
    PROCESSING_STATUS_CHOICES = [
        ('idle', 'Idle'),
        ('pending', 'Pending'),
        ('cleaning', 'Cleaning Images'),
        ('ocr', 'Performing OCR'),
        ('awaiting_review', 'Awaiting Teacher Review'),
        ('pdf', 'Generating PDF'),
        ('email', 'Sending Email'),
        ('completed', 'Completed'),
        ('failed', 'Failed'),
    ]
    # A session in one of these statuses counts as "open".
    OPEN_STATUSES = ('draft', 'capturing')

    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='sessions')
    # The teacher who owns this session. Set by the server, never by the browser.
    # Sessions created before roles existed have no owner (only admins see them).
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name='lesson_sessions')
    title = models.CharField(max_length=200)
    date = models.DateField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='draft')
    cancelled_at = models.DateTimeField(null=True, editable=False)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, editable=False, on_delete=models.PROTECT,
        related_name='cancelled_lessons',
    )
    notes = models.TextField(blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    
    # Automatic processing fields
    processing_status = models.CharField(max_length=20, choices=PROCESSING_STATUS_CHOICES, default='idle')
    processing_error = models.TextField(blank=True, default='')
    processing_started_at = models.DateTimeField(null=True, blank=True)
    processing_completed_at = models.DateTimeField(null=True, blank=True)
    retry_count = models.PositiveIntegerField(default=0)
    pdf_generated = models.BooleanField(default=False)
    email_sent = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(status='cancelled', cancelled_by__isnull=False, cancelled_at__isnull=False)
                    | (~models.Q(status='cancelled') & models.Q(cancelled_by__isnull=True, cancelled_at__isnull=True))
                ),
                name='lesson_cancellation_audit',
            ),
        ]

    def __str__(self):
        return self.title


class Capture(models.Model):
    STATUS_CHOICES = [
        ('queued', 'Queued'),
        ('processing', 'Processing'),
        ('done', 'Done'),
        ('failed', 'Failed'),
    ]
    session = models.ForeignKey(LessonSession, on_delete=models.CASCADE, related_name='captures')
    image = models.ImageField(upload_to='board_images/')
    cleaned_image = models.ImageField(upload_to='board_cleaned/', blank=True, null=True)
    clean_ms = models.PositiveIntegerField(blank=True, null=True)
    original_extracted_text = models.TextField(blank=True, default='')
    extracted_text = models.TextField(blank=True)
    text_reviewed = models.BooleanField(default=False)
    upload_accepted_at = models.DateTimeField(blank=True, null=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='queued')
    ocr_engine = models.CharField(max_length=20, blank=True, default='')
    error_message = models.TextField(blank=True, default='')
    processed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    capture_command = models.OneToOneField(
        'CaptureCommand', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='capture_record')

    def __str__(self):
        return f'Capture for {self.session}'


class CaptureCommand(models.Model):
    """A single capture requested by the ESP32 physical button.

    Each short press creates one row. The browser claims, processes, and
    acknowledges commands individually so no press is silently lost and
    no duplicate image is saved.
    """
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('processing', 'Processing'),
        ('completed', 'Completed'),
        ('failed', 'Failed'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(
        LessonSession, on_delete=models.CASCADE, related_name='capture_commands')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    created_at = models.DateTimeField(auto_now_add=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    claimed_by = models.CharField(max_length=200, null=True, blank=True)
    claim_expires_at = models.DateTimeField(null=True, blank=True)
    error_message = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['created_at']
        indexes = [
            models.Index(fields=['session', 'status']),
            models.Index(fields=['status', 'created_at']),
        ]

    def __str__(self):
        return f'CaptureCommand({self.id}) for {self.session} ({self.status})'


class PdfDocument(models.Model):
    session = models.ForeignKey(LessonSession, on_delete=models.CASCADE, related_name='pdfs')
    capture = models.ForeignKey(Capture, on_delete=models.CASCADE, related_name='pdfs', null=True, blank=True)
    file = models.FileField(upload_to='pdfs/')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'PDF for {self.session}'


class ControllerBoard(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    credential_digest = models.CharField(max_length=64, unique=True)
    enabled = models.BooleanField(default=False)
    last_authenticated_at = models.DateTimeField(null=True, editable=False)
    identity_generation = models.PositiveBigIntegerField(default=1, editable=False)


class ControllerTicket(models.Model):
    digest = models.CharField(max_length=64, primary_key=True)
    board = models.ForeignKey(ControllerBoard, on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    lesson = models.ForeignKey(LessonSession, on_delete=models.CASCADE)
    login = models.ForeignKey('sessions.Session', on_delete=models.CASCADE)
    generation = models.UUIDField()
    action = models.CharField(max_length=7)
    issued_at = models.DateTimeField()
    expires_at = models.DateTimeField(db_index=True)
    consumed_at = models.DateTimeField(null=True)
    receipt = models.JSONField(null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(action__in=['capture', 'end']), name='controller_action'),
            models.CheckConstraint(condition=models.Q(expires_at__gt=models.F('issued_at')), name='controller_expiry'),
            models.CheckConstraint(condition=(models.Q(consumed_at__isnull=True, receipt__isnull=True) |
                                              models.Q(consumed_at__isnull=False, receipt__isnull=False)),
                                   name='controller_receipt'),
        ]


class CameraState(models.Model):
    """Singleton row holding the currently armed camera session.

    There is exactly one row (pk=1). If armed_session is null the camera
    is idle. This makes the armed state survive server restarts and be
    visible to every worker process.
    """
    controller_board = models.OneToOneField(ControllerBoard, null=True, on_delete=models.SET_NULL)
    arm_generation = models.UUIDField(null=True)
    armed_session = models.OneToOneField(
        LessonSession, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='camera_state')
    armed_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_seen = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return 'CameraState(armed_session=%s)' % self.armed_session_id

    def save(self, *args, **kwargs):
        self.pk = 1  # enforce singleton
        super().save(*args, **kwargs)


class AssociationState(models.TextChoices):
    ISSUED = 'issued'
    PENDING = 'pending'
    ACTIVE = 'active'
    EXPIRED = 'expired'
    CANCELLED = 'cancelled'
    RELEASED = 'released'
    REVOKED = 'revoked'


QR_LIVE = ('issued', 'pending', 'active')
QR_OWNED = ('pending', 'active')
QR_CLOSED = ('expired', 'cancelled', 'released', 'revoked')
QR_DIGEST = r'^[0-9a-f]{64}$'


def _qr_shape(*fields):
    return models.Q(**{field + '__isnull': False for field in fields})


class BoardAssociation(models.Model):
    """One offer through closure. No classroom or command authority."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    board = models.ForeignKey(ControllerBoard, on_delete=models.CASCADE)
    station = models.ForeignKey(CameraState, on_delete=models.CASCADE)
    identity_generation = models.PositiveBigIntegerField()
    state = models.CharField(max_length=10, choices=AssociationState.choices)
    token_digest = models.CharField(max_length=64, unique=True, editable=False)
    issued_at = models.DateTimeField()
    token_expires_at = models.DateTimeField()
    teacher = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.CASCADE)
    course = models.ForeignKey(Course, null=True, on_delete=models.CASCADE)
    lesson = models.ForeignKey(LessonSession, null=True, on_delete=models.CASCADE)
    login_digest = models.CharField(max_length=64, null=True, editable=False)
    login_expires_at = models.DateTimeField(null=True)
    claimed_at = models.DateTimeField(null=True)
    confirmation_digest = models.CharField(max_length=64, null=True, editable=False)
    confirmation_expires_at = models.DateTimeField(null=True)
    confirmed_at = models.DateTimeField(null=True)
    last_renewed_at = models.DateTimeField(null=True)
    lease_expires_at = models.DateTimeField(null=True)
    closed_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['station'], condition=models.Q(state__in=QR_LIVE),
                                    name='qr_live_station'),
            models.UniqueConstraint(fields=['board'], condition=models.Q(state__in=QR_LIVE),
                                    name='qr_live_board'),
            models.UniqueConstraint(fields=['login_digest'], condition=models.Q(state__in=QR_OWNED),
                                    name='qr_live_login'),
            models.CheckConstraint(name='qr_window_limits', condition=(
                models.Q(token_expires_at__lte=models.F('issued_at') + timedelta(seconds=60)) &
                models.Q(confirmation_expires_at__lte=models.F('claimed_at') + timedelta(seconds=15)) &
                models.Q(lease_expires_at__lte=Coalesce('last_renewed_at', 'confirmed_at') +
                         timedelta(seconds=120)))),
            models.CheckConstraint(name='qr_offer', condition=models.Q(
                token_digest__regex=QR_DIGEST, identity_generation__gt=0,
                token_expires_at__gt=models.F('issued_at'))),
            models.CheckConstraint(name='qr_closure', condition=(
                models.Q(state__in=QR_LIVE, closed_at__isnull=True) |
                models.Q(state__in=QR_CLOSED, closed_at__isnull=False,
                         closed_at__gte=models.F('issued_at')))),
            models.CheckConstraint(name='qr_claim', condition=(
                models.Q(state__in=('issued', 'expired', 'cancelled', 'revoked'),
                         teacher=None, course=None, lesson=None, login_digest=None,
                         login_expires_at=None, claimed_at=None, confirmation_expires_at=None) |
                (~models.Q(state='issued') &
                 _qr_shape('teacher', 'course', 'login_digest', 'login_expires_at',
                           'claimed_at', 'confirmation_expires_at') &
                 models.Q(login_digest__regex=QR_DIGEST, claimed_at__gte=models.F('issued_at'),
                          claimed_at__lt=models.F('token_expires_at'),
                          login_expires_at__gt=models.F('claimed_at'),
                          confirmation_expires_at__gt=models.F('claimed_at'))))),
            models.CheckConstraint(name='qr_challenge', condition=(
                models.Q(state='pending', confirmation_digest__isnull=False,
                         confirmation_digest__regex=QR_DIGEST) |
                (~models.Q(state='pending') & models.Q(confirmation_digest=None)))),
            models.CheckConstraint(name='qr_lease', condition=(
                (~models.Q(state__in=['active', 'released']) &
                 models.Q(confirmed_at=None, last_renewed_at=None, lease_expires_at=None)) |
                (models.Q(state__in=('active', *QR_CLOSED)) &
                 _qr_shape('claimed_at', 'confirmed_at', 'lease_expires_at') &
                 models.Q(confirmed_at__gte=models.F('claimed_at'),
                          confirmed_at__lt=models.F('confirmation_expires_at'),
                          login_expires_at__gt=models.F('confirmed_at'),
                          lease_expires_at__gt=models.F('confirmed_at')) &
                 (models.Q(last_renewed_at=None) |
                  models.Q(last_renewed_at__gte=models.F('confirmed_at'),
                           last_renewed_at__lt=models.F('lease_expires_at')))))),
            *[models.CheckConstraint(name='qr_close_' + field, condition=(
                models.Q(closed_at=None) | models.Q(**{field: None}) |
                models.Q(closed_at__gte=models.F(field))))
              for field in ('claimed_at', 'confirmed_at', 'last_renewed_at')],
        ]


class BoardAssociationEvent(models.Model):
    """Sanitized snapshots, deliberately independent of session and parent deletion."""
    association_id = models.UUIDField()
    board_id = models.UUIDField()
    station_id = models.PositiveBigIntegerField()
    teacher_id = models.PositiveBigIntegerField(null=True)
    state = models.CharField(max_length=10, choices=AssociationState.choices)
    occurred_at = models.DateTimeField()

    class Meta:
        indexes = [models.Index(fields=['association_id', 'occurred_at'], name='qr_event_history')]
        constraints = [
            models.CheckConstraint(name='qr_event_state',
                                   condition=models.Q(state__in=AssociationState.values)),
        ]


@receiver(models.signals.post_delete, sender='sessions.Session')
def _close_mobile_login(sender, instance, using, **kwargs):
    # Django deletes the session inside the collector transaction (including flush
    # and clear_expired). The session row is already locked before the QR rows.
    if instance.pk.startswith('m1_'):
        from .qr_association import revoke_login
        revoke_login(instance.pk, using)


class ProcessingTask(models.Model):
    """Background task for session processing.
    
    Simple database-backed task queue for automatic session processing.
    A worker process (management command) polls for pending tasks and executes them.
    """
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('running', 'Running'),
        ('completed', 'Completed'),
        ('failed', 'Failed'),
    ]
    TASK_TYPE_CHOICES = [
        ('process_session', 'Process Session'),
        ('retry_session', 'Retry Session'),
        ('ocr_capture', 'OCR Capture'),
    ]
    STAGE_CHOICES = [
        ('queued', 'Queued'),
        ('cleaning', 'Cleaning Images'),
        ('ocr', 'Performing OCR'),
        ('awaiting_review', 'Awaiting Teacher Review'),
        ('pdf', 'Generating PDF'),
        ('done', 'Done'),
        ('failed', 'Failed'),
    ]
    
    session = models.ForeignKey(LessonSession, on_delete=models.CASCADE, related_name='processing_tasks')
    capture = models.ForeignKey(
        Capture,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='ocr_tasks',
    )
    task_type = models.CharField(max_length=20, choices=TASK_TYPE_CHOICES, default='process_session')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    error_message = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    gemini_started_at = models.DateTimeField(blank=True, null=True)
    gemini_finished_at = models.DateTimeField(blank=True, null=True)
    result_saved_at = models.DateTimeField(blank=True, null=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    retry_count = models.PositiveIntegerField(default=0)
    # Progress reporting fields
    progress = models.PositiveIntegerField(default=0)
    stage = models.CharField(max_length=20, choices=STAGE_CHOICES, default='queued')
    stage_detail = models.CharField(max_length=64, blank=True, default='')
    error_summary = models.CharField(max_length=60, blank=True, default='')
    attempt = models.PositiveIntegerField(default=1)
    
    class Meta:
        ordering = ['created_at']
        indexes = [
            models.Index(fields=['status', 'created_at']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['capture'],
                condition=models.Q(task_type='ocr_capture', capture__isnull=False),
                name='uniq_ocr_task_per_capture',
            ),
        ]
    
    def __str__(self):
        return f'ProcessingTask({self.task_type}) for {self.session}'


class StudentProfile(models.Model):
    """Student academic profile linked to a Django User.

    A user with a StudentProfile is a student. The profile carries the
    academic group (program, year level, section) and a unique student id.
    """
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='student_profile',
    )
    student_id = models.CharField(max_length=50, unique=True, null=True, blank=True)
    program = models.CharField(max_length=100, blank=True, default='')
    year_level = models.CharField(max_length=50, blank=True, default='')
    section = models.CharField(max_length=100, blank=True, default='')
    course = models.ForeignKey(
        'Course',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='enrolled_students',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=['student_id']),
            models.Index(fields=['course']),
        ]

    def __str__(self):
        return f'{self.student_id or "-"} - {self.user.username}'


class StudentEnrollment(models.Model):
    """One membership; created_at records row creation, not historical enrollment."""

    student = models.ForeignKey(StudentProfile, on_delete=models.CASCADE, related_name='enrollments')
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='student_enrollments')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['student', 'course'], name='unique_student_course_membership'),
        ]


def generate_registration_code():
    """Generate a secure, non-sequential registration code."""
    import secrets
    return secrets.token_urlsafe(16)


class RegistrationCode(models.Model):
    """One-time-use registration code for student self-registration.

    An admin creates a code. A student presents the code during
    registration to claim a student account.
    """
    code = models.CharField(max_length=64, unique=True, default=generate_registration_code)
    program = models.CharField(max_length=100, blank=True, default='')
    year_level = models.CharField(max_length=50, blank=True, default='')
    section = models.CharField(max_length=100, blank=True, default='')
    expires_at = models.DateTimeField(null=True, blank=True)
    max_registrations = models.PositiveIntegerField()
    registration_count = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='created_registration_codes',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=['code']),
            models.Index(fields=['is_active', 'expires_at']),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(max_registrations__gt=0),
                name='registration_code_max_registrations_positive',
            ),
        ]

    def __str__(self):
        return self.code

    def is_valid(self):
        from django.utils import timezone
        if not self.is_active:
            return False
        if self.expires_at is not None and timezone.now() >= self.expires_at:
            return False
        return self.registration_count < self.max_registrations


class TeacherProfile(models.Model):
    """Teacher account with explicit approval status.

    A user is a teacher only when they have a TeacherProfile with
    approval_status='approved'. Pending and rejected profiles do not
    receive teacher permissions.
    """
    APPROVAL_PENDING = 'pending'
    APPROVAL_APPROVED = 'approved'
    APPROVAL_REJECTED = 'rejected'

    APPROVAL_CHOICES = [
        (APPROVAL_PENDING, 'Pending'),
        (APPROVAL_APPROVED, 'Approved'),
        (APPROVAL_REJECTED, 'Rejected'),
    ]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='teacher_profile',
    )
    approval_status = models.CharField(
        max_length=20,
        choices=APPROVAL_CHOICES,
        default=APPROVAL_PENDING,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=['approval_status']),
        ]

    def __str__(self):
        return f'{self.user.username} - {self.get_approval_status_display()}'

    def is_approved(self):
        return self.approval_status == self.APPROVAL_APPROVED


class Notification(models.Model):
    """In-app notification for a specific recipient.

    Actor may be null for system-generated notifications.
    Notifications are never shared between recipients.
    """
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='notifications',
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sent_notifications',
    )
    verb = models.CharField(max_length=100)
    description = models.TextField()
    read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['recipient', 'read']),
            models.Index(fields=['recipient', '-created_at']),
        ]
        ordering = ['-created_at']

    def __str__(self):
        return f'Notification for {self.recipient.username}: {self.verb}'


def generate_enrollment_code():
    """Generate a secure, non-sequential section enrollment code."""
    import secrets
    return secrets.token_urlsafe(16)


class SectionEnrollmentCode(models.Model):
    """Teacher-generated code for students to join a course section.

    Links a specific Course (subject + section) to the teacher who created
    the code. Students present the code to join the section.
    """
    code = models.CharField(max_length=64, unique=True, default=generate_enrollment_code)
    course = models.ForeignKey(
        'Course',
        on_delete=models.CASCADE,
        related_name='enrollment_codes',
    )
    teacher = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='created_enrollment_codes',
    )
    max_uses = models.PositiveIntegerField()
    use_count = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=['code']),
            models.Index(fields=['course', 'is_active']),
            models.Index(fields=['teacher', 'is_active']),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(max_uses__gt=0),
                name='section_enrollment_code_max_uses_positive',
            ),
        ]

    def __str__(self):
        return f'{self.code} for {self.course.code}'

    def is_valid(self):
        from django.utils import timezone
        if not self.is_active:
            return False
        if self.expires_at is not None and timezone.now() >= self.expires_at:
            return False
        return self.use_count < self.max_uses
