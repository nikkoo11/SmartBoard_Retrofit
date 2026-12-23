import logging
import os
import time
import cv2
from django.conf import settings
from django.utils import timezone
from django.db import transaction
from django.core.files.base import ContentFile

from .models import LessonSession, Capture, PdfDocument, ProcessingTask
from .cleaning_service import clean_board_image
from .ocr_service import run_ocr, run_gemini_ocr, _sanitize_error
from .pdf_service import archive_session_pdf

logger = logging.getLogger(__name__)


class SessionProcessingError(Exception):
    def __init__(self, message, stage=None):
        super().__init__(message)
        self.stage = stage


def _update_task_progress(task, stage, progress, stage_detail='', error_summary=''):
    """Update ProcessingTask progress fields (small, targeted saves)."""
    task.stage = stage
    task.progress = progress
    task.stage_detail = stage_detail
    if error_summary:
        task.error_summary = error_summary[:60]
    task.save(update_fields=['stage', 'progress', 'stage_detail', 'error_summary'])


def _get_or_create_task(session):
    """Get the latest ProcessingTask for this session, or create one."""
    task = ProcessingTask.objects.filter(session=session).order_by('-created_at').first()
    if task is None:
        task = ProcessingTask.objects.create(
            session=session,
            task_type='process_session',
            status='running',
            stage='queued',
            progress=0,
            attempt=1,
        )
    else:
        task.status = 'running'
        task.save(update_fields=['status'])
    return task


def _update_session_status(session, processing_status, error_message=''):
    session.processing_status = processing_status
    if error_message:
        session.processing_error = error_message
    session.save(update_fields=['processing_status', 'processing_error'])


def _clean_all_captures(session, task):
    captures = session.captures.all().order_by('created_at')
    _update_task_progress(task, 'cleaning', 0, '')
    for capture in captures:
        try:
            if not capture.image:
                raise ValueError('Capture has no original image.')
            input_path = capture.image.path
            if not os.path.exists(input_path):
                raise FileNotFoundError('Original image file is missing.')

            output_dir = os.path.join(settings.MEDIA_ROOT, 'board_cleaned')
            os.makedirs(output_dir, exist_ok=True)
            filename = 'cleaned_%s.png' % capture.id
            output_path = os.path.join(output_dir, filename)
            result = clean_board_image(input_path, output_path, strength=0.5)
            with open(output_path, 'rb') as f:
                capture.cleaned_image.save(filename, ContentFile(f.read()), save=False)
            capture.clean_ms = result.get('clean_ms', 0)
            capture.status = 'done'
            capture.processed_at = timezone.now()
            capture.save(update_fields=['cleaned_image', 'clean_ms', 'status', 'processed_at'])
        except Exception as exc:
            logger.error('Capture %s cleaning failed: %s', capture.id, exc)
            capture.status = 'failed'
            capture.error_message = ('Image cleaning failed: %s' % exc)[:500]
            capture.save(update_fields=['status', 'error_message'])
            continue
    _update_task_progress(task, 'cleaning', 30, '')


def _ocr_all_captures(session, task):
    captures = session.captures.all().order_by('created_at')
    total = captures.count()
    _update_task_progress(task, 'ocr', 30, f'0 of {total}' if total else '0 of 0')
    succeeded = 0
    failed = 0

    for i, capture in enumerate(captures, start=1):
        if capture.text_reviewed or (capture.ocr_engine == 'gemini' and capture.status == 'done'):
            if capture.status == 'done':
                succeeded += 1
            elif capture.status == 'failed':
                failed += 1
            progress = 30 + int(i / total * 55) if total else 85
            _update_task_progress(task, 'ocr', progress, f'{i} of {total}')
            continue

        cleaning_succeeded = capture.status != 'failed'
        capture.status = 'processing'
        capture.error_message = ''
        capture.save(update_fields=['status', 'error_message'])

        try:
            if not capture.image:
                raise ValueError('Capture has no original image.')

            use_cleaned_image = (
                cleaning_succeeded
                and capture.cleaned_image
                and os.path.exists(capture.cleaned_image.path)
            )
            source = 'cleaned' if use_cleaned_image else 'original'
            image_path = capture.cleaned_image.path if source == 'cleaned' else capture.image.path
            if not os.path.exists(image_path):
                raise FileNotFoundError('OCR source image is missing.')

            image = cv2.imread(image_path, cv2.IMREAD_GRAYSCALE)
            if image is None:
                raise ValueError('OCR source image could not be decoded.')
            result = run_ocr(
                image,
                psm=6,
                min_conf=0,
                filter='line'
            )
            text = (result.get('text') or '').strip()
        except Exception as exc:
            logger.error('Capture %s OCR failed: %s', capture.id, exc)
            capture.status = 'failed'
            capture.ocr_engine = 'tesseract'
            capture.error_message = ('OCR failed: %s' % exc)[:500]
            capture.processed_at = timezone.now()
            capture.save(update_fields=[
                'status', 'ocr_engine', 'error_message', 'processed_at',
            ])
            failed += 1
        else:
            capture.ocr_engine = 'tesseract'
            capture.processed_at = timezone.now()
            if text:
                with transaction.atomic():
                    locked = Capture.objects.select_for_update().get(pk=capture.pk)
                    locked.ocr_engine = 'tesseract'
                    locked.processed_at = timezone.now()
                    locked.status = 'done'
                    locked.error_message = ''
                    update_fields = ['ocr_engine', 'status', 'error_message', 'processed_at']
                    if not locked.original_extracted_text:
                        locked.original_extracted_text = result['text']
                        update_fields.append('original_extracted_text')
                    if not locked.text_reviewed and not locked.extracted_text.strip():
                        locked.extracted_text = result['text']
                        update_fields.append('extracted_text')
                    locked.save(update_fields=update_fields)
                succeeded += 1
            else:
                capture.status = 'failed'
                capture.error_message = (
                    'OCR returned no text; any existing saved text was preserved.'
                )
                capture.save(update_fields=[
                    'ocr_engine', 'status', 'error_message', 'processed_at',
                ])
                failed += 1

        # Progress scales 30-85 across captures (55 points)
        progress = 30 + int(i / total * 55) if total else 85
        _update_task_progress(task, 'ocr', progress, f'{i} of {total}')

    return {'total': total, 'succeeded': succeeded, 'failed': failed}


def _generate_session_pdf(session):
    if session.pdf_generated:
        logger.info('Session %s: PDF already generated, skipping', session.id)
        return True
    archive_session_pdf(session)
    session.pdf_generated = True
    session.save(update_fields=['pdf_generated'])
    return True


def _send_session_email(session):
    if session.email_sent:
        logger.info('Session %s: Email already sent, skipping', session.id)
        return True
    try:
        from django.core.mail import EmailMessage
        from django.conf import settings
        
        subject = 'SmartBoard Session Complete: %s' % session.title
        body = (
            'Your whiteboard session "%s" has been processed.\n\n'
            'Course: %s\n'
            'Date: %s\n'
            'Captures: %d\n\n'
            'The PDF report is attached.' % (
                session.title,
                session.course.name if session.course else 'N/A',
                session.date,
                session.captures.count()
            )
        )
        pdf_doc = PdfDocument.objects.filter(session=session).order_by('-created_at').first()
        if not pdf_doc or not pdf_doc.file:
            logger.error('Session %s: No PDF document to attach', session.id)
            return False
        
        email = EmailMessage(
            subject=subject,
            body=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[session.owner.email] if session.owner and session.owner.email else [],
        )
        if email.to:
            with pdf_doc.file.open('rb') as f:
                email.attach('session_%s.pdf' % session.id, f.read(), 'application/pdf')
            email.send(fail_silently=False)
            session.email_sent = True
            session.save(update_fields=['email_sent'])
            return True
        else:
            logger.warning('Session %s: No recipient email configured', session.id)
            return False
    except Exception as exc:
        logger.error('Session %s: Email sending failed: %s', session.id, exc)
        return False


def process_session_automatically(session_id):
    """Main entry point for automatic session processing.
    
    This function should be called after the session is ended (long press).
    It cleans captures and runs OCR, then leaves the session for teacher review.
    """
    import cv2
    
    try:
        session = LessonSession.objects.get(pk=session_id)
    except LessonSession.DoesNotExist:
        raise SessionProcessingError('Session not found', stage='init')
    
    if session.status == 'cancelled':
        raise SessionProcessingError('Cannot process a cancelled lesson.', stage='init')
    if session.processing_status == 'completed' or session.pdf_generated or session.status == 'finalized':
        logger.info('Session %s already processed', session_id)
        return {'status': 'already_completed'}
    
    if settings.OCR_UPLOAD_TRIGGER_ENABLED:
        # A legacy job queued before the mode changed must leave Capture jobs alone.
        return {'status': session.processing_status}

    if session.processing_status == 'awaiting_review':
        logger.info('Session %s is already awaiting review', session_id)
        task = ProcessingTask.objects.filter(session=session).order_by('-created_at').first()
        if task and task.status == 'running':
            total = session.captures.count()
            failed = session.captures.filter(status='failed').count()
            _update_task_progress(
                task,
                'awaiting_review',
                100,
                '%d captures; %d need attention' % (total - failed, failed),
            )
        return {'status': 'awaiting_review'}

    if session.processing_status in ('cleaning', 'ocr', 'pdf', 'email'):
        raise SessionProcessingError('Processing already in progress', stage=session.processing_status)
    
    with transaction.atomic():
        session = LessonSession.objects.select_for_update().get(pk=session_id)
        if session.status == 'cancelled':
            raise SessionProcessingError('Cannot process a cancelled lesson.', stage='init')
        session.processing_status = 'pending'
        session.processing_error = ''
        session.processing_started_at = timezone.now()
        session.retry_count = 0
        session.save(update_fields=['processing_status', 'processing_error', 'processing_started_at', 'retry_count'])
        task = _get_or_create_task(session)

    try:
        _update_task_progress(task, 'cleaning', 0, '')
        _update_session_status(session, 'cleaning')
        _clean_all_captures(session, task)
        
        _update_task_progress(task, 'ocr', 30, '')
        _update_session_status(session, 'ocr')
        ocr_result = _ocr_all_captures(session, task)

        _update_task_progress(
            task,
            'awaiting_review',
            100,
            '%d of %d captures processed; %d need attention' % (
                ocr_result['succeeded'], ocr_result['total'], ocr_result['failed'],
            ),
        )
        session.status = 'processing'
        session.processing_status = 'awaiting_review'
        session.processing_error = ''
        session.save(update_fields=['status', 'processing_status', 'processing_error'])
        
        return {'status': 'awaiting_review', **ocr_result}
    
    except SessionProcessingError as exc:
        # Keep last progress, set stage="failed" and short error_summary
        stage_name = exc.stage.upper() if exc.stage else 'Processing'
        _update_task_progress(task, 'failed', task.progress, '',
                              error_summary=f'{stage_name} step failed')
        session.processing_status = 'failed'
        session.processing_error = str(exc)
        session.save(update_fields=['processing_status', 'processing_error'])
        logger.error('Session %s processing failed at %s: %s', session_id, exc.stage, exc)
        return {'status': 'failed', 'error': str(exc), 'stage': exc.stage}
    
    except Exception as exc:
        _update_task_progress(task, 'failed', task.progress, '', error_summary='Processing failed')
        session.processing_status = 'failed'
        session.processing_error = str(exc)[:500]
        session.save(update_fields=['processing_status', 'processing_error'])
        logger.exception('Session %s processing failed with unexpected error', session_id)
        return {'status': 'failed', 'error': str(exc)}


@transaction.atomic
def retry_session_processing(session_id):
    """Retry processing for a failed session (enqueues background task)."""
    try:
        session = LessonSession.objects.select_for_update().get(pk=session_id)
    except LessonSession.DoesNotExist:
        raise SessionProcessingError('Session not found', stage='init')
    
    if session.status == 'cancelled':
        raise SessionProcessingError('Cannot retry a cancelled lesson.', stage='init')
    if session.processing_status != 'failed':
        raise SessionProcessingError('Can only retry failed sessions', stage=session.processing_status)
    
    session.retry_count += 1
    session.processing_error = ''
    session.processing_status = 'pending'
    session.processing_started_at = timezone.now()
    session.save(update_fields=['retry_count', 'processing_error', 'processing_status', 'processing_started_at'])
    
    # Increment attempt on the latest ProcessingTask
    task = ProcessingTask.objects.filter(session=session).order_by('-created_at').first()
    if task:
        task.attempt += 1
        task.stage = 'queued'
        task.progress = 0
        task.stage_detail = ''
        task.error_summary = ''
        task.status = 'pending'
        task.save(update_fields=['attempt', 'stage', 'progress', 'stage_detail', 'error_summary', 'status'])
    
    # Enqueue background processing task
    from .tasks import enqueue_retry_session
    task = enqueue_retry_session(session_id)
    
    return {'status': 'retry_queued', 'task_id': task.id}



def lock_current_task(task):
    """Inside an atomic block, fence writes from an expired OCR claim."""
    tasks = ProcessingTask.objects.select_for_update().filter(pk=task.pk)
    if task.task_type == 'ocr_capture':
        tasks = tasks.filter(status='running', attempt=task.attempt, started_at=task.started_at)
    return tasks.first()


def process_capture_ocr(task):
    """Process a single Capture asynchronously using OpenCV cleaning + Gemini OCR only."""
    if not task.capture_id:
        raise SessionProcessingError('OCR capture task has no capture.', stage='init')

    try:
        capture = Capture.objects.select_related('session').get(pk=task.capture_id)
    except Capture.DoesNotExist:
        raise SessionProcessingError('Referenced capture does not exist.', stage='init')

    if capture.session_id != task.session_id or capture.session is None:
        raise SessionProcessingError('Capture session does not match task session.', stage='init')

    def require_claim():
        if lock_current_task(task) is None:
            raise SessionProcessingError('OCR claim expired.', stage='ocr')

    def _mark_capture_failed(safe_message):
        with transaction.atomic():
            require_claim()
            locked = Capture.objects.select_for_update().get(pk=capture.pk)
            locked.status = 'failed'
            locked.ocr_engine = 'gemini'
            locked.error_message = safe_message[:500]
            locked.processed_at = timezone.now()
            locked.save(update_fields=[
                'status', 'ocr_engine', 'error_message', 'processed_at',
            ])

    with transaction.atomic():
        require_claim()
        capture.status = 'processing'
        capture.ocr_engine = 'gemini'
        capture.error_message = ''
        capture.save(update_fields=['status', 'ocr_engine', 'error_message'])

    if not capture.image:
        safe_msg = 'Capture has no original image.'
        _mark_capture_failed(safe_msg)
        raise SessionProcessingError(safe_msg, stage='cleaning')

    input_path = capture.image.path
    if not os.path.exists(input_path):
        safe_msg = 'Original image file is missing.'
        _mark_capture_failed(safe_msg)
        raise SessionProcessingError(safe_msg, stage='cleaning')

    with transaction.atomic():
        require_claim()
        _update_task_progress(task, 'cleaning', 10, 'Cleaning image')

    output_dir = os.path.join(settings.MEDIA_ROOT, 'board_cleaned')
    os.makedirs(output_dir, exist_ok=True)
    filename = f'cleaned_{capture.id}_{task.pk}_{task.attempt}.png'
    output_path = os.path.join(output_dir, filename)

    try:
        clean_result = clean_board_image(input_path, output_path, strength=0.5)
        with open(output_path, 'rb') as f:
            capture.cleaned_image.save(filename, ContentFile(f.read()), save=False)
        capture.clean_ms = clean_result.get('clean_ms', 0) if isinstance(clean_result, dict) else 0
        with transaction.atomic():
            require_claim()
            capture.save(update_fields=['cleaned_image', 'clean_ms'])
    except Exception as exc:
        safe_msg = _sanitize_error('Image cleaning failed: %s' % exc, max_length=500)
        _mark_capture_failed(safe_msg)
        raise SessionProcessingError(safe_msg, stage='cleaning')

    with transaction.atomic():
        require_claim()
        task.stage = 'ocr'
        task.progress = 40
        task.stage_detail = 'Running Gemini OCR'
        task.gemini_started_at = timezone.now()
        task.save(update_fields=['stage', 'progress', 'stage_detail', 'gemini_started_at'])

    ocr_source_path = capture.cleaned_image.path if capture.cleaned_image else output_path
    try:
        result = run_gemini_ocr(ocr_source_path, capture_id=capture.pk)
    except Exception as exc:
        with transaction.atomic():
            require_claim()
            task.gemini_finished_at = timezone.now()
            task.save(update_fields=['gemini_finished_at'])
        safe_msg = _sanitize_error(str(exc), max_length=500)
        _mark_capture_failed(safe_msg)
        raise SessionProcessingError(safe_msg, stage='ocr')

    task.gemini_finished_at = timezone.now()

    text = result.get('text', '')
    engine = result.get('engine', 'gemini')

    with transaction.atomic():
        require_claim()
        locked_capture = Capture.objects.select_for_update().get(pk=capture.pk)
        locked_capture.ocr_engine = engine
        locked_capture.processed_at = timezone.now()
        locked_capture.status = 'done'
        locked_capture.error_message = ''
        update_fields = ['ocr_engine', 'processed_at', 'status', 'error_message']

        if not locked_capture.original_extracted_text:
            locked_capture.original_extracted_text = text
            update_fields.append('original_extracted_text')

        if not locked_capture.text_reviewed:
            locked_capture.extracted_text = text
            update_fields.append('extracted_text')

        locked_capture.save(update_fields=update_fields)

        task.result_saved_at = timezone.now()
        task.stage = 'done'
        task.progress = 100
        task.stage_detail = 'Completed'
        task.save(update_fields=['gemini_finished_at', 'result_saved_at', 'stage', 'progress', 'stage_detail'])

    return {
        'status': 'completed',
        'capture_id': capture.pk,
        'engine': engine,
        'text_reviewed': locked_capture.text_reviewed,
    }
