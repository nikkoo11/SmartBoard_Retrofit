from django.conf import settings
from django.utils import timezone
from rest_framework.response import Response
from rest_framework import status

from .models import CameraState, LessonSession, CaptureCommand
from .tasks import enqueue_process_session


def lock_state():
    CameraState.objects.get_or_create(pk=1)
    return CameraState.objects.select_for_update().get(pk=1)


def locked_lesson(state):
    if not state.armed_session_id:
        return None
    lesson = LessonSession.objects.select_for_update(no_key=True).get(pk=state.armed_session_id)
    if state.expires_at and state.expires_at <= timezone.now():
        return None
    return lesson


def clear_state(state):
    state.armed_session = None
    state.armed_at = state.expires_at = state.arm_generation = None
    state.save(update_fields=['armed_session', 'armed_at', 'expires_at', 'arm_generation', 'updated_at'])


def end_locked(state, session):
    if session is None:
        return Response({'detail': 'No session is armed.'},
                        status=status.HTTP_409_CONFLICT)
    # Only allow ending if session is actively capturing
    if session.status != 'capturing':
        return Response({
            'detail': 'Session cannot be ended from current state.',
            'session_status': session.status,
        }, status=status.HTTP_409_CONFLICT)
    clear_state(state)
    session.status = 'processing'
    session.ended_at = timezone.now()
    session.processing_error = ''
    session.processing_started_at = timezone.now()
    session.retry_count = 0

    if settings.OCR_UPLOAD_TRIGGER_ENABLED:
        # Upload-triggered Gemini worker handles each Capture asynchronously;
        # do not queue legacy session-wide Tesseract OCR.
        session.processing_status = 'pending' if session.processing_tasks.filter(
            task_type='ocr_capture', capture__isnull=False, status__in=['pending', 'running'],
        ).exists() else 'awaiting_review'
        session.save(update_fields=[
            'status', 'ended_at', 'processing_status',
            'processing_error', 'processing_started_at', 'retry_count',
        ])
    else:
        session.processing_status = 'pending'
        session.save(update_fields=[
            'status', 'ended_at', 'processing_status',
            'processing_error', 'processing_started_at', 'retry_count',
        ])
        enqueue_process_session(session.id)

    return Response({
        'ended': True,
        'session_id': session.id,
        'status': session.status,
        'processing_status': session.processing_status,
        'capture_count': session.captures.count(),
    })


def capture_locked(state, session):
    if session is None:
        return Response({'detail': 'No session is armed.'},
                        status=status.HTTP_409_CONFLICT)
    if session.status != 'capturing':
        return Response({
            'detail': 'Session is not in capturing state.',
            'session_status': session.status,
        }, status=status.HTTP_409_CONFLICT)

    existing = (CaptureCommand.objects
                .filter(session=session)
                .filter(status__in=['pending', 'processing'])
                .order_by('created_at')
                .first())
    if existing:
        return Response({
            'command_id': str(existing.id),
            'session_id': session.id,
            'status': existing.status,
            'detail': 'Unresolved command already exists.',
        }, status=status.HTTP_200_OK)

    command = CaptureCommand.objects.create(session=session, status='pending')
    return Response({
        'command_id': str(command.id),
        'session_id': session.id,
        'status': command.status,
    }, status=status.HTTP_201_CREATED)
