import time
import logging
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone
from django.db import transaction

from apps.core.models import ProcessingTask, LessonSession
from apps.core.processing_service import (
    process_session_automatically,
    process_capture_ocr,
    lock_current_task,
    SessionProcessingError,
)
from apps.core.ocr_service import _sanitize_error
from startup_status import record_poll

logger = logging.getLogger(__name__)


def update_review_readiness(task):
    if task.task_type != 'ocr_capture':
        return
    session = LessonSession.objects.select_for_update().get(pk=task.session_id)
    if session.ended_at and session.processing_status == 'pending' and not session.processing_tasks.filter(
        task_type='ocr_capture', capture__isnull=False, status__in=['pending', 'running'],
    ).exists():
        session.processing_status = 'awaiting_review'
        session.save(update_fields=['processing_status'])


def recover_stale_tasks():
    """Recover interrupted capture OCR only; session jobs have separate retry semantics."""
    now = timezone.now()
    cutoff = now - timedelta(seconds=settings.OCR_STALE_TASK_TIMEOUT_SECONDS)
    requeued = failed = 0
    with transaction.atomic():
        stale = ProcessingTask.objects.select_for_update(skip_locked=True).filter(
            task_type='ocr_capture', status='running', started_at__lt=cutoff,
        ).order_by('session_id', 'pk')
        for task in stale:
            if task.attempt < settings.OCR_MAX_ATTEMPTS:
                # The next claim counts the attempt, not recovery.
                task.status = 'pending'
                task.started_at = None
                task.stage = 'queued'
                task.progress = 0
                task.stage_detail = 'Interrupted OCR; queued for retry.'
                task.save(update_fields=['status', 'started_at', 'stage', 'progress', 'stage_detail'])
                requeued += 1
            else:
                message = _sanitize_error('OCR processing interrupted; maximum attempts reached.', max_length=60)
                task.status = task.stage = 'failed'
                task.completed_at = now
                task.error_message = task.error_summary = task.stage_detail = message
                task.save(update_fields=[
                    'status', 'stage', 'completed_at', 'error_message', 'error_summary', 'stage_detail',
                ])
                update_review_readiness(task)
                failed += 1
    if requeued or failed:
        logger.warning('Stale OCR tasks: %d requeued, %d failed', requeued, failed)
    return requeued, failed


class Command(BaseCommand):
    help = 'Process background processing tasks (run as a worker)'

    def add_arguments(self, parser):
        parser.add_argument(
            '--interval',
            type=int,
            default=5,
            help='Poll interval in seconds (default: 5)'
        )
        parser.add_argument(
            '--once',
            action='store_true',
            help='Process pending tasks once and exit'
        )

    def handle(self, *args, **options):
        interval = options['interval']
        once = options['once']

        self.stdout.write(self.style.SUCCESS('Starting background task worker...'))
        self.stdout.write(f'Poll interval: {interval}s')
        if once:
            self.stdout.write('Running once mode')

        while True:
            try:
                # First poll covers startup and --once as well.
                recover_stale_tasks()
                self.process_pending_tasks()
                record_poll('ok')
            except Exception as e:
                record_poll(type(e).__name__)
                logger.exception('Error in task worker')
                self.stderr.write(f'Worker error: {e}')

            if once:
                break

            time.sleep(interval)

    def process_pending_tasks(self):
        """Find and process the next pending task."""
        # Use select_for_update to prevent multiple workers picking the same task
        with transaction.atomic():
            task = ProcessingTask.objects.select_for_update(skip_locked=True).filter(
                status='pending'
            ).order_by('created_at').first()

            if not task:
                return

            # Mark as running
            task.status = 'running'
            task.started_at = timezone.now()
            update_fields = ['status', 'started_at']
            if task.task_type == 'ocr_capture':
                task.attempt = (task.attempt or 0) + 1
                update_fields.append('attempt')
            task.save(update_fields=update_fields)

        self.stdout.write(f'Processing task {task.id} ({task.task_type}) for session {task.session_id}')

        try:
            if task.task_type == 'process_session':
                result = process_session_automatically(task.session_id)
            elif task.task_type == 'retry_session':
                # For retry, we need to reset the session status first
                session = LessonSession.objects.get(pk=task.session_id)
                session.processing_status = 'pending'
                session.processing_error = ''
                session.processing_started_at = timezone.now()
                session.retry_count += 1
                session.save(update_fields=['processing_status', 'processing_error', 'processing_started_at', 'retry_count'])
                result = process_session_automatically(task.session_id)
            elif task.task_type == 'ocr_capture':
                result = process_capture_ocr(task)
            else:
                raise ValueError(f'Unknown task type: {task.task_type}')

            if isinstance(result, dict) and result.get('status') == 'failed':
                self.handle_task_failure(
                    task,
                    result.get('error') or 'Session processing failed',
                    result.get('stage'),
                )
                return

            # Mark task as completed
            with transaction.atomic():
                task = lock_current_task(task)
                if task is None:
                    return
                task.status = 'completed'
                task.completed_at = timezone.now()
                task.save(update_fields=['status', 'completed_at'])
                update_review_readiness(task)

            self.stdout.write(self.style.SUCCESS(f'Task {task.id} completed: {result}'))

        except SessionProcessingError as exc:
            self.handle_task_failure(task, str(exc), exc.stage)
        except Exception as exc:
            logger.exception(f'Task {task.id} failed with unexpected error')
            self.handle_task_failure(task, str(exc))

    def handle_task_failure(self, task, error_message, stage=None):
        """Mark task as failed and update session."""
        safe_message = _sanitize_error(error_message, max_length=500)
        with transaction.atomic():
            task = lock_current_task(task)
            if task is None:
                return
            task.status = 'failed'
            task.error_message = safe_message
            task.stage = 'failed'
            task.error_summary = safe_message[:60]
            task.completed_at = timezone.now()
            task.save(update_fields=[
                'status', 'error_message', 'stage', 'error_summary', 'completed_at',
            ])
            update_review_readiness(task)

        self.stderr.write(self.style.ERROR(f'Task {task.id} failed: {safe_message}'))
