from rest_framework import viewsets, filters, status, mixins
from rest_framework.decorators import action, api_view, permission_classes, parser_classes, throttle_classes
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.throttling import AnonRateThrottle
from .throttling import (
    DeviceStatusThrottle,
    DeviceProcessingThrottle,
    DeviceCaptureRequestThrottle,
    DeviceCaptureUploadThrottle,
    DeviceEndSessionThrottle,
    DeviceFinalizeThrottle,
    DeviceRetryThrottle,
    DeviceInfoThrottle,
)
from django_filters.rest_framework import DjangoFilterBackend
from django.core.files.base import ContentFile
from django.conf import settings
from django.utils import timezone
from django.contrib.auth import (
    login as django_login, logout as django_logout,
)
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.contrib.auth.decorators import login_required
from datetime import timedelta
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from django.http import FileResponse, JsonResponse
from django.db import DatabaseError, transaction
from django.db.models import F, Q
import logging
import os
import time
import cv2
from .models import Course, CourseMeeting, LessonSession, Capture, PdfDocument, CameraState, CaptureCommand, ProcessingTask, StudentProfile, TeacherProfile, Notification, SectionEnrollmentCode
from .serializers import (CourseSerializer, CourseMeetingSerializer, LessonSessionSerializer,
                          CaptureSerializer, PdfDocumentSerializer, NotificationSerializer)
from .pdf_service import archive_session_pdf, build_capture_pdf, finalize_session_pdf
from .ocr_service import run_ocr, run_gemini_ocr, _sanitize_error
from .cleaning_service import clean_for_ocr, clean_board_image, find_text_region
from .processing_service import process_session_automatically, retry_session_processing, SessionProcessingError
from .tasks import (
    enqueue_retry_session,
    ensure_capture_ocr_task,
)
from rest_framework.exceptions import PermissionDenied, ValidationError
from .permissions import (IsAdminRole, IsAdminOrReadOnly, IsAdminOrTeacherRole,
                          OwnedQuerysetMixin, can_access_session, role_of, is_student)
from uuid import UUID, uuid4
from .lesson_commands import lock_state, locked_lesson, clear_state, capture_locked, end_locked
from .pdf_access import visible_pdfs
from .class_management import assigned_classes
from .permissions import is_admin
from rest_framework.permissions import SAFE_METHODS
from rest_framework.exceptions import NotFound

logger = logging.getLogger(__name__)

from django.middleware.csrf import CsrfViewMiddleware


def _enforce_login_csrf(request):
    """Explicitly enforce Django CSRF checks for the anonymous login endpoint."""
    middleware = CsrfViewMiddleware(lambda req: None)
    return middleware.process_view(request, lambda req: None, (), {})

from django.middleware.csrf import get_token

# ---------------------------------------------------------------- device auth


def _device_token_ok(request):
    """Constant-time check of the shared device token from the Authorization header."""
    import hmac
    expected = getattr(settings, 'DEVICE_TOKEN', '')
    if not expected:
        return False  # no token configured -> device endpoints disabled
    header = request.META.get('HTTP_AUTHORIZATION', '')
    supplied = header[6:] if header.startswith('Token ') else header
    return bool(supplied) and hmac.compare_digest(supplied, expected)


def _device_forbidden():
    return Response({'detail': 'Invalid or missing device token.'},
                    status=status.HTTP_401_UNAUTHORIZED)


def _enforce_csrf(request):
    """Enforce Django CSRF validation on a DRF view.

    DRF's ``@api_view`` wraps every view in ``csrf_exempt`` (see
    ``APIView.as_view``), so Django's middleware-level CSRF check never runs
    on DRF routes. DRF's own ``SessionAuthentication.enforce_csrf`` only runs
    when a user is *already* authenticated, which leaves the anonymous login
    endpoint unprotected.

    This reuses DRF's supported ``CSRFCheck`` helper (a ``CsrfViewMiddleware``
    subclass) so behavior stays consistent with the rest of the framework.
    Raises ``rest_framework.exceptions.PermissionDenied`` (HTTP 403) when the
    request lacks a valid CSRF token.
    """
    from rest_framework.authentication import CSRFCheck

    def dummy_get_response(request):
        return None

    check = CSRFCheck(dummy_get_response)
    # process_request populates request.META['CSRF_COOKIE'] used by process_view
    check.process_request(request)
    reason = check.process_view(request, None, (), {})
    if reason:
        from rest_framework import exceptions
        raise exceptions.PermissionDenied('CSRF Failed: %s' % reason)


def _get_camera_state():
    state, _ = CameraState.objects.get_or_create(pk=1)
    return state


def _armed_session(state, now=None):
    """Return the armed LessonSession if the state is valid and unexpired, else None."""
    if state.armed_session_id is None:
        return None
    now = now or timezone.now()
    if state.expires_at is not None and state.expires_at <= now:
        return None
    return state.armed_session




def _validate_jpeg_upload(file_obj):
    """Validate an uploaded camera image. Returns (ok, error_detail)."""
    if file_obj is None:
        return False, 'No image provided.'
    max_bytes = getattr(settings, 'DEVICE_UPLOAD_MAX_BYTES', 10 * 1024 * 1024)
    if file_obj.size > max_bytes:
        return False, 'File too large.'
    if file_obj.size < 1024:
        return False, 'File too small to be a valid image.'
    content_type = getattr(file_obj, 'content_type', '') or ''
    if content_type not in ('image/jpeg', 'image/jpg'):
        return False, 'Only JPEG images are accepted.'
    data = file_obj.read()
    file_obj.seek(0)
    if not data.startswith(b'\xff\xd8'):
        return False, 'File is not a valid JPEG.'
    import numpy as np
    arr = np.frombuffer(data, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
    if img is None:
        return False, 'Image could not be decoded.'
    return True, None


class CourseViewSet(viewsets.ModelViewSet):
    queryset = Course.objects.select_related('assigned_professor__user').order_by('code')
    serializer_class = CourseSerializer
    permission_classes = [IsAdminOrReadOnly]
    filter_backends = [filters.SearchFilter]
    search_fields = ['name', 'code', 'section']

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        return super().create(request, *args, **kwargs)

    @transaction.atomic
    def update(self, request, *args, **kwargs):
        return super().update(request, *args, **kwargs)

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        course = self.get_object()
        # A course deletion cascades to lessons. Serialize it with cancellation.
        statuses = course.sessions.select_for_update().order_by('pk').values_list('status', flat=True)
        if 'cancelled' in statuses:
            return Response({'detail': 'This course contains retained cancellation history.'}, status=409)
        self.perform_destroy(course)
        return Response(status=204)

    def get_queryset(self):
        qs = super().get_queryset()
        if self.action in ('update', 'partial_update', 'destroy'):
            return qs.select_for_update(of=('self',))
        return qs

class CourseMeetingViewSet(viewsets.ModelViewSet):
    queryset = CourseMeeting.objects.select_related('course').order_by('course', 'weekday', 'start_time')
    serializer_class = CourseMeetingSerializer
    permission_classes = [IsAdminOrReadOnly]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['course']


class LessonSessionViewSet(OwnedQuerysetMixin, viewsets.ModelViewSet):
    queryset = LessonSession.objects.select_related('course').order_by('-date', '-created_at')
    serializer_class = LessonSessionSerializer
    permission_classes = [IsAuthenticated]
    owner_lookup = 'owner'
 
    def check_permissions(self, request):
        super().check_permissions(request)
        if request.method not in SAFE_METHODS and not (
            request.user.is_active and IsAdminOrTeacherRole().has_permission(request, self)
        ):
            raise PermissionDenied()

    def get_serializer(self, *args, **kwargs):
        serializer = super().get_serializer(*args, **kwargs)
        if 'data' in kwargs and not is_admin(self.request.user):
            allowed = assigned_classes(self.request.user)
            if serializer.instance is not None:
                allowed = allowed | Course.objects.filter(pk=serializer.instance.course_id)
            serializer.fields['course'].queryset = allowed
        return serializer

    def lock_destination(self, course):
        locked = Course.objects.select_for_update().get(pk=course.pk)
        if not is_admin(self.request.user) and not assigned_classes(self.request.user).filter(pk=locked.pk).exists():
            raise NotFound()

    @transaction.atomic
    def perform_create(self, serializer):
        self.lock_destination(serializer.validated_data['course'])
        # The owner is always the logged-in user, never a value from the browser.
        serializer.save(owner=self.request.user)

    @transaction.atomic
    def update(self, request, *args, **kwargs):
        return super().update(request, *args, **kwargs)

    def get_queryset(self):
        qs = super().get_queryset()
        if self.action in ('update', 'partial_update', 'arm', 'disarm', 'cancel', 'destroy'):
            return qs.select_for_update(of=('self',))
        return qs

    def perform_update(self, serializer):
        destination = serializer.validated_data.get('course')
        if destination and destination.pk != serializer.instance.course_id:
            self.lock_destination(destination)
        serializer.save()
    filter_backends = [filters.SearchFilter, DjangoFilterBackend]
    search_fields = ['title', 'notes']
    filterset_fields = ['course', 'status']

    @action(detail=False, methods=['post'], url_path='start-now')
    @transaction.atomic
    def start_now(self, request):
        """Create (or resume) today's session for the class that is scheduled now.
 
        - Optional body: {"course": <id>} to choose a course by hand.
        - Without a course, the weekly meetings (CourseMeeting) are checked.
        - A meeting counts as "now" from 15 minutes before it starts until it ends.
        - If the same course already has an open session from today, that session
          is returned (resume). If the open session is from an older day, the
          teacher must finalize it first.
        This only creates the session (status "draft"). The camera is armed
        with the existing /sessions/<id>/arm/ endpoint.
        """
        now = timezone.now()
        if timezone.is_aware(now):
            now = timezone.localtime(now)
        today = now.date()
 
        courses_allowed = Course.objects.all()
        if not is_admin(request.user):
            owned_open = LessonSession.objects.filter(owner=request.user, status__in=LessonSession.OPEN_STATUSES)
            courses_allowed = assigned_classes(request.user) | Course.objects.filter(pk__in=owned_open.values('course_id'))
        course_id = request.data.get('course')
        if course_id:
            try:
                course = courses_allowed.get(pk=course_id)
            except (Course.DoesNotExist, ValueError, TypeError):
                return Response({'detail': 'Course not found.'}, status=status.HTTP_404_NOT_FOUND)
        else:
            soon = (now + timedelta(minutes=15)).time()
            current = now.time()
            meetings = CourseMeeting.objects.select_related('course').filter(
                course__in=courses_allowed, weekday=now.weekday(), start_time__lte=soon, end_time__gte=current)
            courses = {}
            for m in meetings:
                courses[m.course_id] = m.course
            if not courses:
                return Response(
                    {'detail': 'No class is scheduled right now. Please choose a course.'},
                    status=status.HTTP_404_NOT_FOUND)
            if len(courses) > 1:
                return Response({
                    'detail': 'More than one class is scheduled now. Please choose one.',
                    'choices': [{'id': c.id, 'code': c.code, 'name': c.name, 'section': c.section}
                                for c in courses.values()],
                }, status=status.HTTP_409_CONFLICT)
            course = list(courses.values())[0]
 
        course = Course.objects.select_for_update().get(pk=course.pk)
        existing = LessonSession.objects.select_for_update().filter(
            course=course, status__in=LessonSession.OPEN_STATUSES
        ).order_by('-date', '-created_at').first()
        if existing is not None:
            if not can_access_session(request.user, existing):
                return Response(
                    {'detail': 'An open session already exists for this class. '
                               'Ask an admin or its owner to finalize it.'},
                    status=status.HTTP_409_CONFLICT)
            if existing.date == today:
                return Response(self.get_serializer(existing).data, status=status.HTTP_200_OK)
            return Response({
                'detail': 'Session "%s" (%s) is still open for this class. Finalize it first.'
                          % (existing.title, existing.date),
                'open_session': existing.id,
            }, status=status.HTTP_409_CONFLICT)
 
        if not is_admin(request.user) and not assigned_classes(request.user).filter(pk=course.pk).exists():
            raise NotFound()
        session = LessonSession.objects.create(
            course=course,
            title='%s - %s' % (course.code, now.strftime('%a %b %d')),
            date=today,
            status='draft',
            started_at=now,
            owner=request.user,
        )
        return Response(self.get_serializer(session).data, status=status.HTTP_201_CREATED)

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        lesson = self.get_object()
        if lesson.status == 'cancelled':
            return Response({'detail': 'Cancelled lesson history is retained.'}, status=409)
        self.perform_destroy(lesson)
        return Response(status=204)

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def cancel(self, request, pk=None):
        # Same lock order as arm/disarm and device commands. get_object() scopes
        # teachers to their own lessons and locks the current row before validation.
        if not isinstance(request.data, dict) or request.data.get('confirm') is not True:
            return Response({'detail': 'Explicit cancellation confirmation required.'}, status=400)
        state = lock_state()
        lesson = self.get_object()
        if lesson.status == 'cancelled':
            return Response(self.get_serializer(lesson).data)
        if lesson.status not in ('draft', 'processing') or state.armed_session_id == lesson.pk:
            return Response({'detail': 'Only disarmed draft or processing lessons can be cancelled.'}, status=409)
        if lesson.pdf_generated or lesson.email_sent or lesson.captures.exists() or lesson.pdfs.exists():
            return Response({'detail': 'This lesson has content or publication history.'}, status=409)
        if (lesson.processing_status not in ('idle', 'failed', 'awaiting_review')
                or lesson.capture_commands.filter(status__in=['pending', 'processing']).exists()
                or lesson.processing_tasks.filter(status__in=['pending', 'running']).exists()
                or lesson.controllerticket_set.filter(expires_at__gt=timezone.now()).exists()):
            return Response({'detail': 'Processing, a command or a controller ticket is still active.'}, status=409)
        lesson.status = 'cancelled'
        lesson.cancelled_at = timezone.now()
        lesson.cancelled_by = request.user
        lesson.save(update_fields=['status', 'cancelled_at', 'cancelled_by'])
        return Response(self.get_serializer(lesson).data)

    @action(detail=True, methods=['post'], url_path='generate-pdf')
    def generate_pdf(self, request, pk=None):
        session = self.get_object()
        pdf_doc, created = finalize_session_pdf(session)
        serializer = PdfDocumentSerializer(pdf_doc, context={'request': request})
        return Response(serializer.data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    @action(detail=True, methods=['post'], url_path='arm')
    @transaction.atomic
    def arm(self, request, pk=None):
        """Explicitly arm this session for the camera."""
        state = lock_state()
        session = self.get_object()
        if session.status in ('finalized', 'cancelled'):
            return Response({'detail': f'Cannot arm a {session.status} session.'},
                            status=status.HTTP_409_CONFLICT)
        current = _armed_session(state)
        if current is not None and current.pk != session.pk:
            return Response(
                {'detail': 'Another session (%s) is currently armed. Disarm it first.'
                    % current.pk},
                status=status.HTTP_409_CONFLICT)
        minutes = getattr(settings, 'DEVICE_SESSION_TIMEOUT_MINUTES', 120)
        try:
            minutes = int(request.data.get('timeout_minutes', minutes))
        except (TypeError, ValueError):
            minutes = getattr(settings, 'DEVICE_SESSION_TIMEOUT_MINUTES', 120)
        minutes = max(1, min(minutes, 24 * 60))
        now = timezone.now()
        state.arm_generation = uuid4()
        state.armed_session = session
        state.armed_at = now
        state.expires_at = now + timedelta(minutes=minutes)
        state.save(update_fields=['arm_generation', 'armed_session', 'armed_at', 'expires_at', 'updated_at'])
        if session.status != 'capturing':
            session.status = 'capturing'
            session.save(update_fields=['status'])
        return Response({
            'id': session.id, 'status': session.status, 'armed': True,
            'expires_at': state.expires_at,
        })

    @action(detail=True, methods=['post'], url_path='disarm')
    @transaction.atomic
    def disarm(self, request, pk=None):
        """Safely disarm this session (teacher-initiated)."""
        state = lock_state()
        session = self.get_object()
        if state.armed_session_id != session.pk:
            return Response({'detail': 'This session is not the armed session.'},
                            status=status.HTTP_409_CONFLICT)
        clear_state(state)
        if session.status == 'capturing':
            session.status = 'processing'
            session.save(update_fields=['status'])
        return Response({'id': session.id, 'status': session.status, 'armed': False})


class CaptureViewSet(OwnedQuerysetMixin, viewsets.ModelViewSet):
    queryset = Capture.objects.select_related('session').order_by('-created_at')
    serializer_class = CaptureSerializer
    permission_classes = [IsAuthenticated]
    owner_lookup = 'session__owner'

    def get_permissions(self):
        if self.action == 'retry_gemini':
            return [IsAuthenticated(), IsAdminOrTeacherRole()]
        return super().get_permissions()

    def _check_session_access(self, serializer):
        session = serializer.validated_data.get('session')
        if session is not None and not can_access_session(self.request.user, session):
            raise PermissionDenied('You do not have access to this session.')

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        command_id = serializer.validated_data.get('command_id')
        tab_id = serializer.validated_data.get('tab_id')

        try:
            with transaction.atomic():
                lesson = LessonSession.objects.select_for_update().get(pk=serializer.validated_data['session'].pk)
                if not can_access_session(request.user, lesson):
                    raise PermissionDenied()
                if lesson.status == 'cancelled':
                    return Response({'detail': 'Cannot upload to a cancelled lesson.'}, status=409)
                if command_id is not None:
                    try:
                        command = CaptureCommand.objects.select_for_update().get(pk=command_id)
                    except CaptureCommand.DoesNotExist:
                        return Response({'detail': 'Command not found.'},
                                        status=status.HTTP_404_NOT_FOUND)

                    session = serializer.validated_data.get('session')
                    if command.session_id != session.pk:
                        return Response({'detail': 'Command does not belong to this session.'},
                                        status=status.HTTP_400_BAD_REQUEST)

                    if command.claimed_by and command.claimed_by != tab_id:
                        return Response({'detail': 'Command claimed by another tab.'},
                                        status=status.HTTP_403_FORBIDDEN)

                    if command.status == 'completed':
                        existing = Capture.objects.filter(capture_command_id=command_id).first()
                        if existing:
                            if settings.OCR_UPLOAD_TRIGGER_ENABLED:
                                ensure_capture_ocr_task(existing)
                            return Response(self.get_serializer(existing).data, status=status.HTTP_200_OK)
                        return Response({'detail': 'Command already completed but no capture found.'},
                                        status=status.HTTP_409_CONFLICT)

                    # Idempotent retry: existing Capture already linked to this command.
                    existing = Capture.objects.filter(capture_command_id=command_id).first()
                    if existing:
                        if command.status != 'completed':
                            command.status = 'completed'
                            command.save(update_fields=['status'])
                        if settings.OCR_UPLOAD_TRIGGER_ENABLED:
                            ensure_capture_ocr_task(existing)
                        return Response(self.get_serializer(existing).data, status=status.HTTP_200_OK)

                    # Claim if pending. The row lock remains held through persistence.
                    if command.status == 'pending':
                        command.status = 'processing'
                        command.claimed_by = tab_id
                        command.claimed_at = timezone.now()
                        command.claim_expires_at = timezone.now() + timedelta(minutes=5)
                        command.save(update_fields=['status', 'claimed_by', 'claimed_at', 'claim_expires_at'])

                self.perform_create(serializer)
        except (DatabaseError, OSError) as exc:
            logger.error('Capture upload persistence failed (%s)', type(exc).__name__)
            return Response(
                {'detail': 'Capture and OCR task could not be saved.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    def perform_create(self, serializer):
        self._check_session_access(serializer)
        save_kwargs = {}
        if settings.OCR_UPLOAD_TRIGGER_ENABLED:
            save_kwargs['upload_accepted_at'] = timezone.now()
        capture = serializer.save(**save_kwargs)

        # Link Capture to its originating CaptureCommand for idempotency.
        command_id = serializer.validated_data.get('command_id')
        if command_id:
            try:
                command = CaptureCommand.objects.get(pk=command_id)
                capture.capture_command = command
                capture.save(update_fields=['capture_command'])
            except CaptureCommand.DoesNotExist:
                pass

        if settings.OCR_UPLOAD_TRIGGER_ENABLED:
            ensure_capture_ocr_task(capture)

        return capture
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['session']

    @action(detail=True, methods=['post'], url_path='clean')
    def clean(self, request, pk=None):
        capture = self.get_object()
        if settings.OCR_UPLOAD_TRIGGER_ENABLED:
            return Response({'detail': 'Capture processing is managed by the OCR worker.'}, status=409)
        if not capture.image:
            capture.status = 'failed'
            capture.error_message = 'Capture has no image file.'
            capture.save(update_fields=['status', 'error_message'])
            return Response({'detail': 'Capture has no image file.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        capture.status = 'processing'
        capture.error_message = ''
        capture.save(update_fields=['status', 'error_message'])
        input_path = capture.image.path
        if not os.path.exists(input_path):
            capture.status = 'failed'
            capture.error_message = 'Original image file is missing.'
            capture.save(update_fields=['status', 'error_message'])
            return Response({'detail': 'Original image file is missing.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        media_root = settings.MEDIA_ROOT
        output_dir = os.path.join(media_root, 'board_cleaned')
        os.makedirs(output_dir, exist_ok=True)
        filename = 'cleaned_%s.png' % capture.id
        output_path = os.path.join(output_dir, filename)
        try:
            strength = float(request.query_params.get('strength', 0.5))
        except (TypeError, ValueError):
            strength = 0.5
        strength = max(0.0, min(1.0, strength))
        start = time.time()
        try:
            result = clean_board_image(input_path, output_path, strength=strength)
        except Exception as exc:
            capture.status = 'failed'
            capture.error_message = str(exc)[:500]
            capture.save(update_fields=['status', 'error_message'])
            return Response({'detail': 'Could not clean image: %s' % exc}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        elapsed_ms = int((time.time() - start) * 1000)
        with open(output_path, 'rb') as f:
            capture.cleaned_image.save(filename, ContentFile(f.read()), save=False)
        capture.clean_ms = elapsed_ms
        capture.status = 'done'
        from django.utils import timezone
        capture.processed_at = timezone.now()
        capture.save(update_fields=['cleaned_image', 'clean_ms', 'status', 'processed_at'])
        capture.refresh_from_db()
        serializer = CaptureSerializer(capture, context={'request': request})
        data = serializer.data
        data['cropped'] = bool(result.get('cropped')) if isinstance(result, dict) else False
        data['crop_note'] = result.get('crop_note') if isinstance(result, dict) else None
        data['strength'] = strength
        return Response(data, status=status.HTTP_200_OK)


    @action(detail=True, methods=['post'], url_path='generate-pdf')
    def generate_pdf(self, request, pk=None):
        capture = self.get_object()
        if not capture.extracted_text or not capture.extracted_text.strip():
            return Response({'detail': 'Capture has no extracted text.'}, status=status.HTTP_400_BAD_REQUEST)
        pdf_bytes = build_capture_pdf(capture)
        if not pdf_bytes:
            return Response({'detail': 'PDF generation failed.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        with transaction.atomic():
            pdf_doc = PdfDocument.objects.filter(capture=capture).order_by('-created_at').first()
            created = pdf_doc is None
            if created:
                pdf_doc = PdfDocument(session=capture.session, capture=capture)
            filename = 'capture_%s.pdf' % capture.id
            pdf_doc.file.save(filename, ContentFile(pdf_bytes), save=False)
            pdf_doc.save()
        serializer = PdfDocumentSerializer(pdf_doc, context={'request': request})
        return Response(serializer.data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    @action(detail=True, methods=['post'], url_path='ocr')
    def ocr(self, request, pk=None):
        capture = self.get_object()
        if settings.OCR_UPLOAD_TRIGGER_ENABLED:
            return Response({'detail': 'Capture processing is managed by the OCR worker.'}, status=409)
        capture.status = 'processing'
        capture.error_message = ''
        capture.save(update_fields=['status', 'error_message'])
        source = request.query_params.get('source', None)
        psm = int(request.query_params.get('psm', 6))
        save = request.query_params.get('save', '0') == '1'
        crop = request.query_params.get('crop', '0') == '1'
        try:
            min_conf = int(request.query_params.get('min_conf', 0))
        except (TypeError, ValueError):
            min_conf = 0
        min_conf = max(0, min(90, min_conf))
        filt = request.query_params.get('filter', 'line')
        if filt not in ('word', 'line'):
            return Response({'detail': 'Invalid filter.'}, status=status.HTTP_400_BAD_REQUEST)
        if psm not in (3, 4, 6, 11):
            return Response({'detail': 'Invalid psm.'}, status=status.HTTP_400_BAD_REQUEST)
        if not capture.image:
            capture.status = 'failed'
            capture.error_message = 'Capture has no image.'
            capture.save(update_fields=['status', 'error_message'])
            return Response({'detail': 'Capture has no image.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        if source is None:
            source = 'cleaned' if (capture.cleaned_image and os.path.exists(capture.cleaned_image.path)) else 'original'
        if source not in ('original', 'cleaned', 'threshold'):
            return Response({'detail': 'Invalid source.'}, status=status.HTTP_400_BAD_REQUEST)
        cropped = False
        engine = request.query_params.get('engine', 'tesseract')
        if engine not in ('tesseract', 'gemini'):
            return Response({'detail': 'Invalid engine.'}, status=status.HTTP_400_BAD_REQUEST)
        if engine == 'gemini':
            if source == 'threshold':
                return Response({'detail': 'Threshold source is not supported by Gemini OCR.'}, status=status.HTTP_400_BAD_REQUEST)
            if source == 'cleaned':
                if not (capture.cleaned_image and os.path.exists(capture.cleaned_image.path)):
                    capture.status = 'failed'
                    capture.error_message = 'No cleaned image available.'
                    capture.save(update_fields=['status', 'error_message'])
                    return Response({'detail': 'No cleaned image available for this capture.'}, status=status.HTTP_400_BAD_REQUEST)
                image_path = capture.cleaned_image.path
            else:
                if not capture.image or not os.path.exists(capture.image.path):
                    capture.status = 'failed'
                    capture.error_message = 'Capture original image file is missing.'
                    capture.save(update_fields=['status', 'error_message'])
                    return Response({'detail': 'Capture original image file is missing.'}, status=status.HTTP_400_BAD_REQUEST)
                image_path = capture.image.path

            start_gemini = time.time()
            try:
                model_param = request.query_params.get('model')
                kwargs = {'model': model_param} if model_param else {}
                result = run_gemini_ocr(
                    image_path, capture_id=capture.id, **kwargs
                )
            except Exception as exc:
                safe_error = _sanitize_error(
                    str(exc), os.environ.get('GEMINI_API_KEY')
                )
                logger.error(
                    'Gemini OCR failed for capture %s (%s)',
                    capture.id,
                    type(exc).__name__,
                )
                capture.status = 'failed'
                capture.ocr_engine = 'gemini'
                capture.error_message = safe_error[:500]
                capture.save(update_fields=['status', 'ocr_engine', 'error_message'])
                return Response(
                    {'detail': 'Gemini OCR failed: %s' % safe_error},
                    status=status.HTTP_502_BAD_GATEWAY,
                )

            elapsed_ms = int((time.time() - start_gemini) * 1000)
            from django.utils import timezone
            with transaction.atomic():
                locked = Capture.objects.select_for_update().get(pk=capture.id)
                saved = False
                if save and result['text'].strip() and not locked.text_reviewed:
                    locked.extracted_text = result['text']
                    saved = True
                if not locked.original_extracted_text and result['text'].strip():
                    locked.original_extracted_text = result['text']
                locked.status = 'done'
                locked.ocr_engine = result.get('engine', 'gemini')
                locked.processed_at = timezone.now()
                locked.error_message = ''
                locked.save()
            payload = {
                'source': source,
                'psm': None,
                'filter': None,
                'text': result['text'],
                'confidence': None,
                'ms': elapsed_ms,
                'saved': saved,
                'cropped': False,
                'min_conf': min_conf,
                'chars': len(result['text']),
                'words_dropped': 0,
                'lines_kept': 0,
                'lines_dropped': 0,
                'engine': result.get('engine', 'gemini'),
                'model': result.get('model', 'gemini'),
            }
            if not result['text'].strip():
                payload['detail'] = 'No text was detected.'
            return Response(payload, status=status.HTTP_200_OK)
        try:
            if source == 'original':
                img = cv2.imread(capture.image.path, cv2.IMREAD_GRAYSCALE)
                if img is None:
                    raise ValueError('Cannot read image')
            elif source == 'cleaned':
                if not (capture.cleaned_image and os.path.exists(capture.cleaned_image.path)):
                    capture.status = 'failed'
                    capture.error_message = 'No cleaned image available.'
                    capture.save(update_fields=['status', 'error_message'])
                    return Response({'detail': 'No cleaned image.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
                img = cv2.imread(capture.cleaned_image.path, cv2.IMREAD_GRAYSCALE)
                if img is None:
                    raise ValueError('Cannot read image')
            else:
                img = clean_for_ocr(capture.image.path)
            if crop:
                img, box = find_text_region(img)
                cropped = box is not None
                # upscale
                try:
                    h, w = img.shape[:2]
                    if w < 2000:
                        factor = min(3.0, 2000.0 / max(1, w))
                        if factor > 1.0:
                            img = cv2.resize(img, (int(w * factor), int(h * factor)), interpolation=cv2.INTER_CUBIC)
                except Exception:
                    pass
        except Exception as exc:
            capture.status = 'failed'
            capture.ocr_engine = 'tesseract'
            capture.error_message = str(exc)[:500]
            capture.save(update_fields=['status', 'ocr_engine', 'error_message'])
            return Response({'detail': 'Could not prepare image: %s' % exc}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        try:
            result = run_ocr(img, psm=psm, min_conf=min_conf, filter=filt)
        except Exception as exc:
            capture.status = 'failed'
            capture.ocr_engine = 'tesseract'
            capture.error_message = str(exc)[:500]
            capture.save(update_fields=['status', 'ocr_engine', 'error_message'])
            return Response({'detail': str(exc)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        from django.utils import timezone
        with transaction.atomic():
            locked = Capture.objects.select_for_update().get(pk=capture.id)
            saved = False
            if save and result['text'].strip() and not locked.text_reviewed:
                locked.extracted_text = result['text']
                saved = True
            if not locked.original_extracted_text and result['text'].strip():
                locked.original_extracted_text = result['text']
            locked.status = 'done'
            locked.ocr_engine = result.get('engine', 'tesseract')
            locked.processed_at = timezone.now()
            locked.error_message = ''
            locked.save()
        payload = {'source': source, 'psm': psm, 'filter': filt, 'text': result['text'], 'confidence': result['confidence'], 'ms': result['ms'], 'saved': saved, 'cropped': cropped, 'min_conf': min_conf, 'chars': len(result['text']), 'words_dropped': result.get('words_dropped', 0), 'lines_kept': result.get('lines_kept', 0), 'lines_dropped': result.get('lines_dropped', 0)}
        if not result['text'].strip():
            payload['detail'] = 'No text was detected.'
        return Response(payload, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'], url_path='retry-gemini')
    def retry_gemini(self, request, *args, **kwargs):
        capture = self.get_object()
        if settings.OCR_UPLOAD_TRIGGER_ENABLED:
            MAX_CAPTURE_OCR_RETRIES = 3
            with transaction.atomic():
                locked_capture = Capture.objects.select_for_update().get(pk=capture.pk)
                task = ProcessingTask.objects.select_for_update().filter(
                    capture_id=locked_capture.pk,
                    task_type='ocr_capture',
                ).first()
                if task is None:
                    return Response(
                        {'detail': 'No OCR task exists for this capture.'},
                        status=status.HTTP_409_CONFLICT,
                    )
                if task.status in ('pending', 'running'):
                    return Response(
                        {'detail': 'Capture OCR task is already pending or running.'},
                        status=status.HTTP_409_CONFLICT,
                    )
                if task.status != 'failed' or locked_capture.status != 'failed':
                    return Response(
                        {'detail': 'Only failed captures can be retried.'},
                        status=status.HTTP_409_CONFLICT,
                    )
                if (task.retry_count or 0) >= MAX_CAPTURE_OCR_RETRIES:
                    return Response(
                        {'detail': 'Maximum retry attempts reached for this capture.'},
                        status=status.HTTP_409_CONFLICT,
                    )

                task.status = 'pending'
                task.stage = 'queued'
                task.progress = 0
                task.stage_detail = ''
                task.error_message = ''
                task.error_summary = ''
                task.started_at = None
                task.gemini_started_at = None
                task.gemini_finished_at = None
                task.result_saved_at = None
                task.completed_at = None
                task.retry_count = (task.retry_count or 0) + 1
                task.save(update_fields=[
                    'status', 'stage', 'progress', 'stage_detail',
                    'error_message', 'error_summary', 'started_at',
                    'gemini_started_at', 'gemini_finished_at',
                    'result_saved_at', 'completed_at', 'retry_count',
                ])

                locked_capture.status = 'queued'
                locked_capture.ocr_engine = 'gemini'
                locked_capture.error_message = ''
                locked_capture.save(update_fields=['status', 'ocr_engine', 'error_message'])

            return Response(
                {
                    'queued': True,
                    'capture_id': locked_capture.pk,
                    'task_id': task.pk,
                    'status': locked_capture.status,
                    'task_status': task.status,
                    'retry_count': task.retry_count,
                },
                status=status.HTTP_202_ACCEPTED,
            )

        if capture.status != 'failed':
            return Response(
                {'detail': 'Only failed captures can be retried.'},
                status=status.HTTP_409_CONFLICT,
            )

        claimed = Capture.objects.filter(
            pk=capture.pk,
            status='failed',
        ).update(
            status='processing',
            ocr_engine='gemini',
            error_message='',
        )
        if not claimed:
            return Response(
                {'detail': 'Capture retry is already in progress.'},
                status=status.HTTP_409_CONFLICT,
            )

        start_gemini = time.time()
        try:
            result = run_gemini_ocr(
                capture.image.path,
                capture_id=capture.pk,
            )
            text = result['text']
            elapsed_ms = int((time.time() - start_gemini) * 1000)
            payload = {
                'source': 'original',
                'psm': None,
                'filter': None,
                'text': text,
                'confidence': None,
                'ms': elapsed_ms,
                'saved': False,
                'cropped': False,
                'min_conf': 0,
                'chars': len(text),
                'words_dropped': 0,
                'lines_kept': 0,
                'lines_dropped': 0,
                'engine': 'gemini',
                'model': result.get('model', 'gemini'),
            }
            if not text.strip():
                payload['detail'] = 'No text was detected.'

            capture.status = 'done'
            capture.ocr_engine = 'gemini'
            capture.error_message = ''
            capture.processed_at = timezone.now()
            capture.save(update_fields=[
                'status',
                'ocr_engine',
                'error_message',
                'processed_at',
            ])
            return Response(payload, status=status.HTTP_200_OK)
        except Exception as exc:
            logger.error(
                'Gemini OCR retry failed for capture %s (%s)',
                capture.pk,
                type(exc).__name__,
            )
            safe_error = 'Retry failed; provider details were omitted.'
            Capture.objects.filter(
                pk=capture.pk,
                status='processing',
            ).update(
                status='failed',
                ocr_engine='gemini',
                error_message=safe_error[:500],
            )
            return Response(
                {'detail': 'Gemini OCR failed: %s' % safe_error},
                status=status.HTTP_502_BAD_GATEWAY,
            )

class PdfDocumentViewSet(OwnedQuerysetMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin,
                         mixins.DestroyModelMixin, viewsets.GenericViewSet):
    """PDFs are only created by the generate-pdf actions, never by hand.

    Admins see all PDFs. Teachers see PDFs from their own sessions.
    Students see only PDFs from sessions belonging to their assigned course.
    """
    queryset = PdfDocument.objects.select_related('session', 'session__course').order_by('-created_at')
    serializer_class = PdfDocumentSerializer
    owner_lookup = 'session__owner'

    def get_queryset(self):
        queryset = visible_pdfs(self.request.user)
        if self.action != 'list' or 'course_id' not in self.request.query_params:
            return queryset
        values = self.request.query_params.getlist('course_id')
        value = values[0]
        if (len(values) != 1 or len(value) > 19 or not value.isascii() or not value.isdecimal()
                or not 0 < int(value) <= 2**63 - 1):
            raise ValidationError({'course_id': 'Expected one positive integer course ID.'})
        return queryset.filter(session__course_id=int(value))

    def get_permissions(self):
        if self.action == 'destroy':
            return [IsAdminRole()]
        return [IsAuthenticated()]
    filter_backends = [filters.SearchFilter, DjangoFilterBackend]
    search_fields = ['session__title', 'session__course__name']
    filterset_fields = ['session']

    @action(detail=True, methods=['get'], url_path='download')
    def download(self, request, pk=None):
        """Serve the PDF file through an authorized endpoint.

        Uses the same filtered queryset as the list/retrieve endpoints,
        so authorization is enforced: students only see their enrolled
        cohort, teachers only their own sessions, admins everything.
        Anonymous users receive 403.

        Query param ?download=1 triggers attachment disposition;
        otherwise the PDF is served inline for viewing.
        """
        pdf = self.get_object()
        file_path = pdf.file.path
        as_attachment = request.query_params.get('download', '0') == '1'
        response = FileResponse(
            open(file_path, 'rb'),
            content_type='application/pdf',
            as_attachment=as_attachment,
        )
        filename = pdf.file.name.split('/')[-1]
        disposition = 'attachment' if as_attachment else 'inline'
        response['Content-Disposition'] = '%s; filename="%s"' % (disposition, filename)
        return response


# ------------------------------------------------------------ device endpoints


@api_view(['GET'])
@permission_classes([AllowAny])
@throttle_classes([DeviceStatusThrottle])
def device_status(request):
    """Camera polls this to learn whether (and which) session is armed."""
    if not _device_token_ok(request):
        return _device_forbidden()
    state = _get_camera_state()
    # Record device last_seen whenever the ESP32 polls device status.
    state.last_seen = timezone.now()
    state.save(update_fields=['last_seen'])
    session = _armed_session(state)
    if session is None:
        # Check if there's a session that was recently armed but is now processing/finalized
        # This allows the ESP32 to detect when processing completes
        return Response({
            'armed': False,
            'session_status': 'idle',
        })
    # Age of the oldest *unresolved* CaptureCommand for this session.
    # Both 'pending' (queued, not yet claimed) and 'processing' (claimed by a
    # browser tab, image capture/upload in progress) count as unresolved: the
    # ESP32 must stay in the capture-pending state until the command reaches a
    # terminal state ('completed'/'failed'). Considering only 'pending' made
    # the firmware think the command was done while a capture was still being
    # processed, so the next button press was wrongly reported as FAILED.
    oldest_unresolved = CaptureCommand.objects.filter(
        session=session, status__in=['pending', 'processing']
    ).order_by('created_at').first()
    pending_command_age_seconds = None
    if oldest_unresolved:
        pending_command_age_seconds = int((timezone.now() - oldest_unresolved.created_at).total_seconds())
    return Response({
        'armed': True,
        'session_id': session.id,
        'session_title': session.title,
        'session_status': session.status,
        'expires_at': state.expires_at,
        'capture_count': session.captures.count(),
        'pending_command_age_seconds': pending_command_age_seconds,
        # Explicit unresolved flag + status (additive, backward compatible).
        'unresolved_command': oldest_unresolved is not None,
        'unresolved_command_status': oldest_unresolved.status if oldest_unresolved else None,
    })


class CameraClaimThrottle(AnonRateThrottle):
    scope = 'camera_claim'
    rate = '120/min'


def _camera_owner(request):
    # Separate daemon instances, including a restarted daemon, from browser tabs.
    return 'camera:' + request.headers.get('X-Camera-Id', 'default')[:128]


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([CameraClaimThrottle])
def camera_claim(request):
    if not _device_token_ok(request):
        return _device_forbidden()
    with transaction.atomic():
        session = locked_lesson(lock_state())
        if session is None or session.status != 'capturing':
            return Response(status=204)
        now = timezone.now()
        command = CaptureCommand.objects.select_for_update(skip_locked=True).filter(
            Q(status='pending') | Q(status='processing', claim_expires_at__lte=now),
            session=session,
        ).order_by('created_at', 'pk').first()
        if command is None:
            return Response(status=204)
        command.status = 'processing'
        command.claimed_by = _camera_owner(request)
        command.claimed_at = now
        command.claim_expires_at = now + timedelta(minutes=5)
        command.save(update_fields=['status', 'claimed_by', 'claimed_at', 'claim_expires_at'])
        return Response({'command_id': str(command.pk), 'session_id': session.pk})


@api_view(['POST'])
@permission_classes([AllowAny])
@parser_classes([MultiPartParser, FormParser])
@throttle_classes([DeviceCaptureUploadThrottle])
def device_capture(request):
    """Receive a JPEG from the camera and attach it to the armed session.

    The session is resolved server-side; the camera never sends a session id.
    Only accepts captures when the session is actively capturing.
    """
    if not _device_token_ok(request):
        return _device_forbidden()
    state = _get_camera_state()
    session = _armed_session(state)
    if session is None:
        return Response({'detail': 'No session is armed.'},
                        status=status.HTTP_409_CONFLICT)
    # Reject captures if session is not in capturing state
    if session.status != 'capturing':
        return Response({
            'detail': 'Session is not in capturing state.',
            'session_status': session.status,
        }, status=status.HTTP_409_CONFLICT)
    file_obj = request.FILES.get('image')
    ok, error = _validate_jpeg_upload(file_obj)
    if not ok:
        return Response({'detail': error}, status=status.HTTP_400_BAD_REQUEST)

    try:
        with transaction.atomic():
            command = None
            current = locked_lesson(lock_state())
            if not current or current.pk != session.pk or current.status != 'capturing':
                return Response({'detail': 'Armed session changed.'}, status=409)
            if 'command_id' in request.data:
                try:
                    command_id = UUID(str(request.data['command_id']))
                except ValueError:
                    return Response({'detail': 'Invalid command_id.'}, status=400)
                command = CaptureCommand.objects.select_for_update().filter(
                    pk=command_id, session=current,
                ).first()
                if command is None:
                    return Response({'detail': 'Command not found for this session.'}, status=404)
                if command.status == 'completed':
                    existing = Capture.objects.filter(capture_command=command, session=current).first()
                    if existing is None:
                        return Response({'detail': 'Completed command has no capture.'}, status=409)
                    if settings.OCR_UPLOAD_TRIGGER_ENABLED:
                        ensure_capture_ocr_task(existing)
                    return Response({'capture_id': existing.pk, 'session_id': current.pk, 'status': current.status})
                if (command.status != 'processing' or command.claimed_by != _camera_owner(request)
                        or not command.claim_expires_at or command.claim_expires_at <= timezone.now()):
                    return Response({'detail': 'No active camera claim.'}, status=409)

            capture = Capture(session=session, image=file_obj, capture_command=command)
            if settings.OCR_UPLOAD_TRIGGER_ENABLED:
                capture.upload_accepted_at = timezone.now()
            capture.save()
            if settings.OCR_UPLOAD_TRIGGER_ENABLED:
                ensure_capture_ocr_task(capture)
            if command:
                command.status = 'completed'
                command.save(update_fields=['status'])
    except (DatabaseError, OSError) as exc:
        logger.error('Device Capture upload persistence failed (%s)', type(exc).__name__)
        return Response(
            {'detail': 'Capture and OCR task could not be saved.'},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    return Response({
        'capture_id': capture.id,
        'session_id': session.id,
        'status': session.status,
    }, status=status.HTTP_201_CREATED)


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([DeviceEndSessionThrottle])
@transaction.atomic
def device_end_session(request):
    """Long-press on the camera ends the armed session and triggers automatic processing."""
    if not _device_token_ok(request):
        return _device_forbidden()
    state = lock_state()
    return end_locked(state, locked_lesson(state))


# ---------------------------------------------------------------- capture commands (device + teacher)


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([DeviceCaptureRequestThrottle])
def device_capture_request(request):
    """ESP32 short press: create a pending CaptureCommand for the armed session.

    The ESP32 never uploads image bytes. It only signals intent.
    """
    if not _device_token_ok(request):
        return _device_forbidden()
    with transaction.atomic():
        state = lock_state()
        return capture_locked(state, locked_lesson(state))


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def device_capture_commands(request):
    """Teacher lists pending capture commands for armed session(s).

    Only the session owner may list commands. Returns commands with
    status=pending by default; ?status=all returns all statuses.
    When status=pending, also returns processing commands whose
    claim_expires_at has passed (reclaimable by another tab).
    """
    user = request.user
    status_filter = request.query_params.get('status', 'pending')
    session_id = request.query_params.get('session')

    qs = CaptureCommand.objects.select_related('session').filter(
        session__owner=user)

    if session_id:
        qs = qs.filter(session_id=session_id)

    if status_filter == 'pending':
        # Return pending commands plus processing commands with expired leases
        qs = qs.filter(
            Q(status='pending') |
            Q(status='processing', claim_expires_at__lte=timezone.now())
        )
    elif status_filter != 'all':
        qs = qs.filter(status=status_filter)

    qs = qs.order_by('created_at')
    data = [{
        'command_id': str(c.id),
        'session_id': c.session_id,
        'session_title': c.session.title,
        'status': c.status,
        'created_at': c.created_at.isoformat(),
        'claimed_by': c.claimed_by,
        'error_message': c.error_message,
    } for c in qs]
    return Response({'commands': data, 'count': len(data)})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
@transaction.atomic
def device_capture_command_claim(request, command_id):
    """Atomically claim a pending capture command for this browser tab.

    Uses select_for_update() inside a transaction to ensure only one tab
    can claim a command at a time. Expired claims (claim_expires_at in the
    past) are reclaimable.
    """
    user = request.user
    tab_id = request.data.get('tab_id') or request.headers.get('X-Tab-Id')
    if not tab_id:
        return Response({'detail': 'tab_id is required.'},
                        status=status.HTTP_400_BAD_REQUEST)

    try:
        command = CaptureCommand.objects.select_for_update().get(pk=command_id)
    except CaptureCommand.DoesNotExist:
        return Response({'detail': 'Command not found.'},
                        status=status.HTTP_404_NOT_FOUND)

    # Session ownership check
    if command.session.owner_id != user.pk:
        return Response({'detail': 'Not your session.'},
                        status=status.HTTP_403_FORBIDDEN)

    # Session must still be active (not finalized)
    if command.session.status in ('finalized', 'cancelled'):
        return Response({
            'detail': f'Session is {command.session.status}; command cancelled.',
            'command_id': str(command.id),
        }, status=status.HTTP_409_CONFLICT)

    # Already terminal?
    if command.status in ('completed', 'failed'):
        return Response({
            'detail': 'Command already terminal: %s' % command.status,
            'command_id': str(command.id),
            'status': command.status,
        }, status=status.HTTP_409_CONFLICT)

    # Reclaimable if claim expired
    if (command.status == 'processing' and
            command.claim_expires_at and
            command.claim_expires_at <= timezone.now()):
        # Expired: allow reclamation
        pass
    elif command.status == 'processing':
        # Currently held by another tab (or this one)
        return Response({
            'detail': 'Command already claimed by another tab.',
            'command_id': str(command.id),
            'claimed_by': command.claimed_by,
        }, status=status.HTTP_409_CONFLICT)

    # Claim it
    command.status = 'processing'
    command.claimed_by = tab_id
    command.claimed_at = timezone.now()
    command.claim_expires_at = timezone.now() + timedelta(minutes=5)
    command.save(update_fields=[
        'status', 'claimed_by', 'claimed_at', 'claim_expires_at'])

    return Response({
        'command_id': str(command.id),
        'status': command.status,
        'session_id': command.session_id,
        'claimed_by': command.claimed_by,
        'claim_expires_at': command.claim_expires_at.isoformat(),
    }, status=status.HTTP_200_OK)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
@transaction.atomic
def device_capture_command_complete(request, command_id):
    """Mark a claimed command as completed, linking it to the saved Capture.

    Idempotent: if already completed, returns success without changes.
    Uses capture_command FK on Capture to prevent duplicate uploads.
    """
    user = request.user
    capture_id = request.data.get('capture_id')
    if not capture_id:
        return Response({'detail': 'capture_id is required.'},
                        status=status.HTTP_400_BAD_REQUEST)

    try:
        command = CaptureCommand.objects.select_for_update().get(pk=command_id)
    except CaptureCommand.DoesNotExist:
        return Response({'detail': 'Command not found.'},
                        status=status.HTTP_404_NOT_FOUND)

    if command.session.owner_id != user.pk:
        return Response({'detail': 'Not your session.'},
                        status=status.HTTP_403_FORBIDDEN)

    tab_id = request.data.get('tab_id') or request.headers.get('X-Tab-Id')
    if tab_id and command.claimed_by and tab_id != command.claimed_by:
        return Response({'detail': 'Command claimed by another tab.'},
                        status=status.HTTP_403_FORBIDDEN)
    if command.status == 'failed':
        return Response({'detail': 'Command already failed.'},
                        status=status.HTTP_409_CONFLICT)

    # Verify the Capture exists, belongs to this session, and is not already
    # linked to a different command (duplicate prevention).
    try:
        capture = Capture.objects.select_for_update().get(pk=capture_id)
    except (Capture.DoesNotExist, ValueError, TypeError):
        return Response({'detail': 'Capture not found.'},
                        status=status.HTTP_404_NOT_FOUND)

    if capture.session_id != command.session_id:
        return Response({'detail': 'Capture does not belong to this session.'},
                        status=status.HTTP_400_BAD_REQUEST)

    if capture.capture_command_id and capture.capture_command_id != command.pk:
        return Response({
            'detail': 'Capture already linked to another command.',
            'command_id': str(command.id),
        }, status=status.HTTP_400_BAD_REQUEST)

    if command.status == 'completed':
        if capture.capture_command_id != command.pk:
            return Response({'detail': 'Completed command has a different capture.'},
                            status=status.HTTP_400_BAD_REQUEST)
        return Response({
            'command_id': str(command.id),
            'status': 'completed',
            'capture_id': str(capture.id),
            'detail': 'Already completed.',
        }, status=status.HTTP_200_OK)

    if capture.capture_command_id is None:
        if Capture.objects.filter(capture_command=command).exists():
            return Response({'detail': 'Command already linked to another capture.'},
                            status=status.HTTP_400_BAD_REQUEST)
        capture.capture_command = command
        capture.save(update_fields=['capture_command'])

    command.status = 'completed'
    command.save(update_fields=['status'])

    return Response({
        'command_id': str(command.id),
        'status': 'completed',
        'capture_id': str(capture.id),
    }, status=status.HTTP_200_OK)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
@transaction.atomic
def device_capture_command_fail(request, command_id):
    """Mark a command as failed with an error message.

    Commands can be retried later (frontend creates a new command or
    re-queues). Never silently discard.
    """
    user = request.user
    error_message = request.data.get('error_message', '')

    try:
        command = CaptureCommand.objects.select_for_update().get(pk=command_id)
    except CaptureCommand.DoesNotExist:
        return Response({'detail': 'Command not found.'},
                        status=status.HTTP_404_NOT_FOUND)

    if command.session.owner_id != user.pk:
        return Response({'detail': 'Not your session.'},
                        status=status.HTTP_403_FORBIDDEN)

    if command.status in ('completed', 'failed'):
        return Response({
            'detail': 'Command already terminal: %s' % command.status,
            'command_id': str(command.id),
        }, status=status.HTTP_409_CONFLICT)

    command.status = 'failed'
    command.error_message = error_message or 'Unknown failure.'
    command.save(update_fields=['status', 'error_message'])

    return Response({
        'command_id': str(command.id),
        'status': 'failed',
        'error_message': command.error_message,
    }, status=status.HTTP_200_OK)


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([DeviceFinalizeThrottle])
@transaction.atomic
def device_finalize(request):
    """Long-press finalization: generate one cumulative session PDF."""
    if not _device_token_ok(request):
        return _device_forbidden()
    state = lock_state()
    session = locked_lesson(state)
    if session is None:
        return Response({'detail': 'No session is armed.'}, status=status.HTTP_409_CONFLICT)
    clear_state(state)
    if session.captures.count() == 0:
        if session.status == 'capturing':
            session.status = 'processing'
            session.save(update_fields=['status'])
        return Response({'detail': 'No captures to finalize.', 'session_id': session.id, 'status': session.status}, status=status.HTTP_400_BAD_REQUEST)
    if session.status == 'capturing':
        session.status = 'processing'
        session.save(update_fields=['status'])
    pdf_doc, created = archive_session_pdf(session)
    serializer = PdfDocumentSerializer(pdf_doc, context={'request': request})
    return Response({'finalized': True, 'pdf': serializer.data, 'session_id': session.id, 'status': session.status}, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([DeviceRetryThrottle])
def device_retry_processing(request):
    """Retry automatic processing for a failed session (device-initiated)."""
    if not _device_token_ok(request):
        return _device_forbidden()
    state = _get_camera_state()
    session = _armed_session(state)
    if session is None:
        # Allow retry by session_id in request body for failed sessions
        session_id = request.data.get('session_id')
        if not session_id:
            return Response({'detail': 'No session armed and no session_id provided.'},
                            status=status.HTTP_409_CONFLICT)
        try:
            session = LessonSession.objects.get(pk=session_id)
        except LessonSession.DoesNotExist:
            return Response({'detail': 'Session not found.'}, status=status.HTTP_404_NOT_FOUND)
    
    if session.status == 'cancelled':
        return Response({'detail': 'Cannot retry a cancelled lesson.'}, status=409)
    if session.processing_status != 'failed':
        return Response({
            'detail': 'Can only retry failed sessions.',
            'current_processing_status': session.processing_status,
        }, status=status.HTTP_409_CONFLICT)
    
    try:
        result = enqueue_retry_session(session.id)
    except SessionProcessingError as exc:
        return Response({'detail': str(exc)}, status=409)
    return Response({
        'retried': True,
        'session_id': session.id,
        'processing_status': 'pending',
        'result': {'status': 'retry_queued', 'task_id': result.id},
    })


@api_view(['GET'])
@permission_classes([AllowAny])
@throttle_classes([DeviceProcessingThrottle])
def device_processing_status(request):
    """Get processing status for the armed session or a specific session."""
    if not _device_token_ok(request):
        return _device_forbidden()
    state = _get_camera_state()
    session = _armed_session(state)
    if session is None:
        session_id = request.query_params.get('session_id')
        if session_id:
            try:
                session = LessonSession.objects.get(pk=session_id)
            except LessonSession.DoesNotExist:
                return Response({'detail': 'Session not found.'}, status=status.HTTP_404_NOT_FOUND)
        else:
            return Response({
                'armed': False,
                'session_status': 'idle',
                'processing_status': 'idle',
            })
    tasks = session.processing_tasks.order_by('-created_at')
    task = None
    if settings.OCR_UPLOAD_TRIGGER_ENABLED:
        task = tasks.filter(task_type='ocr_capture', capture__isnull=False,
                            status__in=['pending', 'running']).first()
    if task is None:
        task = tasks.first()
    state_str = 'none'
    progress = 0
    stage = 'queued'
    stage_detail = ''
    error_summary = ''
    attempt = 1
    if task:
        stage = task.stage
        progress = task.progress
        stage_detail = task.stage_detail
        error_summary = task.error_summary
        attempt = task.attempt
        if task.stage == 'queued':
            state_str = 'queued'
        elif task.stage in ('cleaning', 'ocr', 'pdf'):
            state_str = 'processing'
        elif task.stage == 'awaiting_review':
            state_str = 'awaiting_review'
        elif task.stage == 'done':
            state_str = 'completed'
        elif task.stage == 'failed':
            state_str = 'failed'
    return Response({
        'armed': True,
        'session_id': session.id,
        'session_status': session.status,
        'processing_status': session.processing_status,
        'processing_error': session.processing_error,
        'pdf_generated': session.pdf_generated,
        'email_sent': session.email_sent,
        'retry_count': session.retry_count,
        'expires_at': state.expires_at,
        # New progress reporting fields
        'state': state_str,
        'progress': progress,
        'stage': stage,
        'stage_detail': stage_detail,
        'error_summary': error_summary,
        'attempt': attempt,
    })


@api_view(['GET'])
@permission_classes([IsAdminOrTeacherRole])
@throttle_classes([DeviceInfoThrottle])
def device_info(request):
    """Admin or teacher-authenticated endpoint for device last-seen status.

    Returns device_last_seen (ISO timestamp or null) and device_online
    (true if seen in the last 10 seconds). The device token is never
    sent to the frontend.
    """
    from django.utils import timezone as _tz
    from datetime import timedelta as _td
    state = _get_camera_state()
    last_seen = state.last_seen
    online = bool(last_seen and (_tz.now() - last_seen) <= _td(seconds=10))
    return Response({
        'device_last_seen': last_seen.isoformat() if last_seen else None,
        'device_online': online,
    })


# ---------------------------------------------------------------- teacher auth

def _safe_username(user):
    """Return a display-friendly username, falling back to the account id."""
    username = getattr(user, 'username', '') or ''
    if username:
        return username
    return 'user_%s' % getattr(user, 'pk', '')


def _teacher_approval_status(user):
    """Return teacher approval status, or null when no TeacherProfile exists."""
    if not user or not user.is_authenticated:
        return None
    profile = getattr(user, 'teacher_profile', None)
    if profile is None:
        return None
    return profile.approval_status


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([AnonRateThrottle])
def auth_login(request):
    """Authenticate an account by username or registered email and start a session.

    Accepts ``username`` and ``password``. Returns a generic error for any
    invalid credential so callers cannot enumerate registered accounts.

    CSRF is enforced explicitly by ``_enforce_csrf`` because DRF's
    ``@api_view`` wraps this view in ``csrf_exempt`` and DRF's own
    session-auth CSRF check only runs for already-authenticated users.
    """
    _enforce_csrf(request)
    username = (request.data.get('username') or '').strip()
    password = request.data.get('password') or ''

    if not username or not password:
        return Response({'detail': 'Username and password are required.'},
                        status=status.HTTP_400_BAD_REQUEST)

    from .auth_credentials import check_credentials
    user = check_credentials(request, username, password)
    if user is None:
        # Generic message: do not reveal whether the username exists.
        return Response({'detail': 'Invalid credentials.'},
                        status=status.HTTP_401_UNAUTHORIZED)

    django_login(request, user)
    return Response({
        'authenticated': True,
        'user': {
            'id': user.pk,
            'username': _safe_username(user),
            'display_name': _safe_username(user),
            'role': role_of(user),
            'teacher_approval_status': _teacher_approval_status(user),
        },
    })


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([AnonRateThrottle])
def auth_register_student(request):
    """Register a new student account.

    Accepts first_name, last_name, email, password, confirm_password.
    Optionally accepts full_name (if first_name/last_name are missing,
    full_name is split into first/last name).
    Creates a Django User and a linked StudentProfile with empty academic
    fields until the student joins a section via an enrollment code.

    CSRF is enforced explicitly because ``@api_view`` wraps this view in
    ``csrf_exempt``.
    """
    _enforce_csrf(request)

    first_name = (request.data.get('first_name') or '').strip()
    last_name = (request.data.get('last_name') or '').strip()
    full_name = (request.data.get('full_name') or '').strip()
    email = (request.data.get('email') or '').strip().lower()
    password = request.data.get('password') or ''
    confirm_password = request.data.get('confirm_password') or ''

    # Required fields.
    if not email or not password or not confirm_password:
        return Response({'detail': 'Email and password are required.'},
                        status=status.HTTP_400_BAD_REQUEST)

    # Build full_name from first_name/last_name, or split full_name if provided.
    if first_name and last_name:
        full_name = f'{first_name} {last_name}'
    elif full_name:
        name_parts = full_name.split(' ', 1)
        first_name = name_parts[0]
        last_name = name_parts[1] if len(name_parts) > 1 else ''
    else:
        return Response({'detail': 'First name and last name are required.'},
                        status=status.HTTP_400_BAD_REQUEST)

    # Password match.
    if password != confirm_password:
        return Response({'detail': 'Passwords do not match.'},
                        status=status.HTTP_400_BAD_REQUEST)

    # Email uniqueness.
    User = __import__('django.contrib.auth', fromlist=['get_user_model']).get_user_model()
    if User.objects.filter(email=email).exists():
        return Response({'detail': 'An account with this email already exists.'},
                        status=status.HTTP_400_BAD_REQUEST)

    # Password validation.
    try:
        validate_password(password)
    except DjangoValidationError as exc:
        return Response({'detail': list(exc.messages)},
                        status=status.HTTP_400_BAD_REQUEST)

    # Atomic creation: no partial User or StudentProfile on failure.
    from django.db import transaction
    try:
        with transaction.atomic():
            user = User.objects.create_user(
                username=email,
                email=email,
                password=password,
                first_name=first_name,
                last_name=last_name,
            )
            StudentProfile.objects.create(
                user=user,
                student_id=None,
                program='',
                year_level='',
                section='',
            )
    except Exception:
        return Response({'detail': 'Registration failed. Please try again.'},
                        status=status.HTTP_400_BAD_REQUEST)

    return Response({
        'id': user.pk,
        'username': user.username,
        'display_name': full_name,
        'email': user.email,
        'role': role_of(user),
    }, status=status.HTTP_201_CREATED)


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([AnonRateThrottle])
def auth_register_teacher(request):
    """Register a new teacher account with pending approval status.

    Accepts first_name, last_name, email, password, and confirm_password.
    Optionally accepts full_name (if first_name/last_name are missing,
    full_name is split into first/last name).
    Creates a Django User and a linked TeacherProfile with
    approval_status='pending'. The teacher receives no permissions
    until an admin approves the account.

    CSRF is enforced explicitly because ``@api_view`` wraps this view in
    ``csrf_exempt``.
    """
    _enforce_csrf(request)

    first_name = (request.data.get('first_name') or '').strip()
    last_name = (request.data.get('last_name') or '').strip()
    full_name = (request.data.get('full_name') or '').strip()
    email = (request.data.get('email') or '').strip().lower()
    password = request.data.get('password') or ''
    confirm_password = request.data.get('confirm_password') or ''

    # Required fields.
    if not email or not password or not confirm_password:
        return Response({'detail': 'Email and password are required.'},
                        status=status.HTTP_400_BAD_REQUEST)

    # Build full_name from first_name/last_name, or split full_name if provided.
    if first_name and last_name:
        full_name = f'{first_name} {last_name}'
    elif full_name:
        name_parts = full_name.split(' ', 1)
        first_name = name_parts[0]
        last_name = name_parts[1] if len(name_parts) > 1 else ''
    else:
        return Response({'detail': 'First name and last name are required.'},
                        status=status.HTTP_400_BAD_REQUEST)

    # Password match.
    if password != confirm_password:
        return Response({'detail': 'Passwords do not match.'},
                        status=status.HTTP_400_BAD_REQUEST)

    # Email uniqueness.
    User = __import__('django.contrib.auth', fromlist=['get_user_model']).get_user_model()
    if User.objects.filter(email=email).exists():
        return Response({'detail': 'An account with this email already exists.'},
                        status=status.HTTP_400_BAD_REQUEST)

    # Password validation.
    try:
        validate_password(password)
    except DjangoValidationError as exc:
        return Response({'detail': list(exc.messages)},
                        status=status.HTTP_400_BAD_REQUEST)

    # Atomic creation: no partial User or TeacherProfile on failure.
    from django.db import transaction
    try:
        with transaction.atomic():
            user = User.objects.create_user(
                username=email,
                email=email,
                password=password,
                first_name=first_name,
                last_name=last_name,
            )
            TeacherProfile.objects.create(
                user=user,
                approval_status='pending',
            )
    except Exception:
        return Response({'detail': 'Registration failed. Please try again.'},
                        status=status.HTTP_400_BAD_REQUEST)

    # Notify all active administrators about the new pending teacher.
    admin_users = User.objects.filter(is_superuser=True, is_active=True)
    for admin in admin_users:
        Notification.objects.create(
            recipient=admin,
            actor=user,
            verb='teacher_registered',
            description=f'New teacher {full_name} ({email}) has registered and awaits approval.',
        )

    return Response({
        'id': user.pk,
        'username': user.username,
        'display_name': full_name,
        'email': user.email,
        'role': role_of(user),
    }, status=status.HTTP_201_CREATED)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def student_join_section(request):
    """Student joins a course section using an enrollment code.

    Only authenticated students with a StudentProfile may enroll.
    The enrollment code determines the student's academic assignment.
    Client-supplied academic fields are never trusted.
    """
    # Verify user is a student (has an approved StudentProfile)
    if not is_student(request.user):
        return Response({'detail': 'Only students can join sections.'},
                        status=status.HTTP_403_FORBIDDEN)

    code = (request.data.get('code') or '').strip()
    if not code:
        return Response({'detail': 'Enrollment code is required.'},
                        status=status.HTTP_400_BAD_REQUEST)

    try:
        with transaction.atomic():
            # Use the same course-first order as code rotation. Re-read the
            # code under lock so a rotation while waiting invalidates it.
            course_id = SectionEnrollmentCode.objects.values_list('course_id', flat=True).get(code=code)
            course = Course.objects.select_for_update().get(pk=course_id)
            enrollment_code = SectionEnrollmentCode.objects.select_for_update().get(
                course_id=course_id, code=code)

            # Validate code: active, not expired, not at max uses.
            if not enrollment_code.is_valid():
                return Response({'detail': 'Invalid or expired enrollment code.'},
                                status=status.HTTP_400_BAD_REQUEST)

            # Get the student's profile.
            try:
                student_profile = StudentProfile.objects.select_for_update().get(user=request.user)
            except StudentProfile.DoesNotExist:
                return Response({'detail': 'Student profile not found.'},
                                status=status.HTTP_400_BAD_REQUEST)

            _, created = student_profile.enrollments.get_or_create(course=course)
            if not created:
                return Response({'detail': 'Already enrolled in this section.', 'course_id': course.pk})

            # Increment only for a newly inserted membership.
            enrollment_code.use_count = F('use_count') + 1
            enrollment_code.save(update_fields=['use_count', 'updated_at'])

            return Response({
                'detail': "Successfully enrolled in section.",
                'course': {
                    'code': course.code,
                    'name': course.name,
                    'section': course.section,
                },
                'program': student_profile.program,
                'year_level': course.year_level,
                'section': course.section,
            }, status=status.HTTP_200_OK)

    except (SectionEnrollmentCode.DoesNotExist, Course.DoesNotExist):
        return Response({'detail': 'Invalid enrollment code.'},
                        status=status.HTTP_400_BAD_REQUEST)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def auth_logout(request):
    """End the authenticated teacher's session."""
    if settings.MOBILE_CONTROLLER_ENABLED and settings.SESSION_ENGINE == 'django.contrib.sessions.backends.db':
        from django.contrib.sessions.models import Session
        with transaction.atomic():
            Session.objects.select_for_update().filter(pk=request.session.session_key).first()
            django_logout(request)
    else:
        django_logout(request)
    return Response({'logged_out': True})


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def auth_me(request):
    """Return safe information about the currently authenticated user."""
    user = request.user
    data = {
        'id': user.pk,
        'username': _safe_username(user),
        'display_name': _safe_username(user),
        'role': role_of(user),
        'teacher_approval_status': _teacher_approval_status(user),
        'is_authenticated': True,
    }
    if data['role'] == 'student':
        courses = Course.objects.filter(student_enrollments__student__user=user).select_related(
            'assigned_professor__user').order_by('pk')
        enrollments = []
        for course in courses:
            professor = course.assigned_professor
            enrollments.append({
                'id': course.pk, 'code': course.code, 'name': course.name,
                'year_level': course.year_level, 'section': course.section,
                'assigned_professor': {'id': professor.pk, 'username': professor.user.username}
                if professor else None,
            })
        data['enrollments'] = enrollments
        # Compatibility only when there is exactly one unambiguous class.
        data['enrollment'] = ({k: v for k, v in enrollments[0].items() if k != 'assigned_professor'}
                              if len(enrollments) == 1 else None)
    return Response(data)


@ensure_csrf_cookie
def csrf_token(request):
    return JsonResponse({
        'detail': 'CSRF cookie set.',
        'csrfToken': get_token(request),
    })



# ---------------------------------------------------------------------------
# Notification API (Stage 4D-6A)
# ---------------------------------------------------------------------------

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def notification_list(request):
    """Return the authenticated user's own notifications, newest first.

    Uses the project's default pagination (PageNumberPagination, 20 per page).
    select_related('actor') avoids N+1 queries when serializing the actor.
    """
    qs = (
        Notification.objects
        .filter(recipient=request.user)
        .select_related('actor')
        .order_by('-created_at')
    )
    paginator = PageNumberPagination()
    page = paginator.paginate_queryset(qs, request)
    if page is not None:
        serializer = NotificationSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)
    serializer = NotificationSerializer(qs, many=True)
    return Response(serializer.data)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def notification_unread_count(request):
    """Return the count of unread notifications for the authenticated user."""
    count = Notification.objects.filter(
        recipient=request.user,
        read=False,
    ).count()
    return Response({'unread_count': count})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def notification_mark_read(request, notification_id):
    """Mark a single notification as read.

    Only the notification's recipient can mark it. A notification belonging
    to another user, or a nonexistent ID, results in zero rows updated.
    Idempotent: marking an already-read notification is a no-op.
    """
    updated = Notification.objects.filter(
        id=notification_id,
        recipient=request.user,
    ).update(read=True)
    return Response({
        'detail': 'Notification marked as read.',
        'updated_count': updated,
    })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def notification_mark_all_read(request):
    """Mark all unread notifications as read for the authenticated user.

    Returns the number of notifications that were actually updated.
    """
    updated = Notification.objects.filter(
        recipient=request.user,
        read=False,
    ).update(read=True)
    return Response({
        'detail': 'All notifications marked as read.',
        'updated_count': updated,
    })
