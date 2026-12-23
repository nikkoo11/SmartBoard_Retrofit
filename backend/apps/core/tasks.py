from django.utils import timezone
from django.db import transaction
import logging

from .models import Capture, ProcessingTask, LessonSession
from .processing_service import process_session_automatically, SessionProcessingError

logger = logging.getLogger(__name__)


def _lock_for_enqueue(session_id):
    if LessonSession.objects.select_for_update().get(pk=session_id).status == 'cancelled':
        raise SessionProcessingError('Cannot enqueue a cancelled lesson.', stage='init')


def ensure_capture_ocr_task(capture):
    """Return the single OCR task associated with a persisted Capture."""
    if capture is None or capture.pk is None:
        raise ValueError('A persisted Capture is required.')

    task, _ = ProcessingTask.objects.get_or_create(
        capture_id=capture.pk,
        task_type='ocr_capture',
        defaults={
            'session_id': capture.session_id,
            'status': 'pending',
            'attempt': 0,
        },
    )
    return task


def enqueue_process_session(session_id):
    """Enqueue a session processing task."""
    with transaction.atomic():
        _lock_for_enqueue(session_id)
        # Check if there's already a pending/running task for this session
        existing = ProcessingTask.objects.filter(
            session_id=session_id,
            status__in=['pending', 'running']
        ).first()
        if existing:
            logger.info('Task already exists for session %s: %s', session_id, existing.id)
            return existing

        task = ProcessingTask.objects.create(
            session_id=session_id,
            task_type='process_session',
            status='pending',
        )
    logger.info('Enqueued processing task %s for session %s', task.id, session_id)
    return task


def enqueue_retry_session(session_id):
    """Enqueue a session retry task."""
    with transaction.atomic():
        _lock_for_enqueue(session_id)
        # Check if there's already a pending/running task for this session
        existing = ProcessingTask.objects.filter(
            session_id=session_id,
            status__in=['pending', 'running']
        ).first()
        if existing:
            logger.info('Retry task already exists for session %s: %s', session_id, existing.id)
            return existing

        task = ProcessingTask.objects.create(
            session_id=session_id,
            task_type='retry_session',
            status='pending',
        )
    logger.info('Enqueued retry task %s for session %s', task.id, session_id)
    return task
