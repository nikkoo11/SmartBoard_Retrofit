import os
import logging
from uuid import uuid4
from io import BytesIO
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader
from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException, ValidationError
from .models import LessonSession, PdfDocument


class PdfNotReady(APIException):
    status_code = 409


def _ready_captures(session):
    if session.status == 'cancelled':
        raise PdfNotReady('Cancelled lessons cannot be finalized.')
    captures = list(session.captures.select_for_update().order_by('created_at', 'pk'))
    if not captures:
        raise ValidationError({'detail': 'This session has no captures yet.'})
    if settings.OCR_UPLOAD_TRIGGER_ENABLED:
        if session.status in LessonSession.OPEN_STATUSES:
            raise PdfNotReady('End the capture session before generating the final PDF.')
        if session.capture_commands.filter(status__in=['pending', 'processing']).exists():
            raise PdfNotReady('Wait for outstanding capture commands to finish.')
    tasks = session.processing_tasks.filter(task_type='ocr_capture', capture__isnull=False)
    if tasks.filter(status__in=['pending', 'running']).exists():
        raise PdfNotReady('Wait for all capture OCR tasks to finish.')
    if any(c.status == 'failed' for c in captures) or tasks.filter(status='failed').exclude(
        capture__text_reviewed=True, capture__status='done',
    ).exists():
        raise PdfNotReady('Review and save the text for each failed capture first.')
    if settings.OCR_UPLOAD_TRIGGER_ENABLED and any(c.status != 'done' for c in captures):
        raise PdfNotReady('Some captures still need processing.')
    return captures


def finalize_session_pdf(session):
    """Publish a new teacher final PDF and completion metadata in one commit."""
    storage = PdfDocument._meta.get_field('file').storage
    new_name = None
    try:
        with transaction.atomic(durable=True):
            session = LessonSession.objects.select_for_update().get(pk=session.pk)
            existing = session.pdfs.filter(capture__isnull=True).first()
            if existing or session.status == 'finalized' or session.pdf_generated:
                if (session.status == 'finalized' and session.pdf_generated
                        and session.processing_status == 'completed' and session.processing_completed_at
                        and existing and existing.file and storage.exists(existing.file.name)
                        and storage.size(existing.file.name) > 0):
                    return existing, False
                raise PdfNotReady('Existing PDF or finalization metadata is inconsistent; no changes made.')
            captures = _ready_captures(session)
            session.status = 'finalized'  # Render intended status; not yet persisted.
            content = ContentFile(build_session_pdf(session, captures))
            name = 'pdfs/session_%s_%s.pdf' % (session.pk, uuid4().hex)
            if storage.exists(name):
                raise PdfNotReady('PDF storage name conflict; no changes made.')
            new_name = name
            new_name = storage.save(name, content)
            pdf = PdfDocument.objects.create(session=session, file=new_name)
            session.processing_status = 'completed'
            session.pdf_generated = True
            session.processing_completed_at = timezone.now()
            session.save(update_fields=['status', 'processing_status', 'pdf_generated', 'processing_completed_at'])
    except Exception:
        if new_name:
            try:
                storage.delete(new_name)
            except Exception:
                logging.getLogger(__name__).exception('Could not remove uncommitted final PDF %s', new_name)
        raise
    return pdf, True


@transaction.atomic
def archive_session_pdf(session):
    session = LessonSession.objects.select_for_update().get(pk=session.pk)
    captures = _ready_captures(session)
    pdf = PdfDocument.objects.filter(session=session, capture__isnull=True).order_by('-created_at').first()
    created = pdf is None
    if created:
        pdf = PdfDocument(session=session)
    pdf.file.save('session_%s.pdf' % session.pk, ContentFile(build_session_pdf(session, captures)), save=False)
    pdf.save()
    return pdf, created


def build_session_pdf(session, captures=None):
    buffer = BytesIO()
    c = canvas.Canvas(buffer, pagesize=letter)
    width, height = letter

    y = height - 72
    c.setFont('Helvetica-Bold', 16)
    c.drawString(72, y, 'SmartBoard Session Report')
    y -= 30
    c.setFont('Helvetica', 12)
    c.drawString(72, y, 'Course: %s - %s' % (getattr(session.course, 'code', ''), getattr(session.course, 'name', '')))
    y -= 18
    c.drawString(72, y, 'Session: %s' % session.title)
    y -= 18
    c.drawString(72, y, 'Date: %s' % session.date)
    y -= 18
    c.drawString(72, y, 'Status: %s' % session.status)
    y -= 40

    if captures is None:
        captures = session.captures.order_by('created_at', 'pk')
    for cap in captures:
        if y < 200:
            c.showPage()
            y = height - 72
        try:
            cleaned = getattr(cap, 'cleaned_image', None)
            img_path = None
            caption = 'Original image (not cleaned)'
            if cleaned:
                try:
                    cleaned_path = cleaned.path
                except Exception:
                    cleaned_path = None
                if cleaned_path and os.path.exists(cleaned_path):
                    img_path = cleaned_path
                    caption = 'Cleaned image (gentle)'
            if img_path is None:
                img_path = cap.image.path
                caption = 'Original image (not cleaned)'
            if os.path.exists(img_path):
                img = ImageReader(img_path)
                img_w, img_h = img.getSize()
                max_w = width - 144
                available_h = y - 72 - 40
                scale = min(max_w / img_w if img_w > 0 else 1, available_h / img_h if img_h > 0 else 1)
                draw_w = img_w * scale
                draw_h = img_h * scale
                if y - draw_h < 72:
                    c.showPage()
                    y = height - 72
                    available_h = y - 72 - 40
                    scale = min(max_w / img_w if img_w > 0 else 1, available_h / img_h if img_h > 0 else 1)
                    draw_w = img_w * scale
                    draw_h = img_h * scale
                c.drawImage(img, 72, y - draw_h, width=draw_w, height=draw_h)
                y -= draw_h + 10
                c.setFont('Helvetica-Oblique', 9)
                c.drawString(72, y, caption)
                y -= 16
            else:
                c.setFont('Helvetica-Oblique', 10)
                c.drawString(72, y, '(Image file not found)')
                y -= 18
        except Exception:
            c.setFont('Helvetica-Oblique', 10)
            c.drawString(72, y, '(Image file not found)')
            y -= 18
        c.setFont('Helvetica', 10)
        text = cap.extracted_text if cap.text_reviewed or cap.extracted_text.strip() else '(No text extracted)'
        text_obj = c.beginText(72, y)
        text_obj.setFont('Helvetica', 10)
        for line in text.splitlines() or ['']:
            if len(line) > 90:
                words = line.split(' ')
                cur = ''
                for w in words:
                    if len(cur) + len(w) + 1 > 90 and cur:
                        text_obj.textLine(cur)
                        y -= 12
                        cur = w
                    else:
                        cur = (cur + ' ' + w).strip() if cur else w
                if cur:
                    text_obj.textLine(cur)
                    y -= 12
            else:
                text_obj.textLine(line)
                y -= 12
            if y < 72:
                c.drawText(text_obj)
                c.showPage()
                text_obj = c.beginText(72, height - 72)
                y = height - 72
        c.drawText(text_obj)
        y -= 24

    page_count = c.getPageNumber()
    for p in range(1, page_count + 1):
        c.setFont('Helvetica', 8)
        c.drawRightString(width - 72, 36, 'Page %d' % p)

    c.save()
    pdf_bytes = buffer.getvalue()
    buffer.close()
    return pdf_bytes


def build_capture_pdf(capture):
    from io import BytesIO
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas
    from reportlab.lib.utils import ImageReader
    import os
    buffer = BytesIO()
    c = canvas.Canvas(buffer, pagesize=letter)
    width, height = letter
    y = height - 72
    c.setFont('Helvetica-Bold', 16)
    c.drawString(72, y, 'SmartBoard Capture Report')
    y -= 30
    c.setFont('Helvetica', 12)
    session = capture.session
    c.drawString(72, y, 'Course: %s - %s' % (getattr(session.course, 'code', ''), getattr(session.course, 'name', '')))
    y -= 18
    c.drawString(72, y, 'Session: %s' % session.title)
    y -= 18
    c.drawString(72, y, 'Date: %s' % session.date)
    y -= 40
    try:
        cleaned = getattr(capture, 'cleaned_image', None)
        img_path = None
        if cleaned:
            try:
                cleaned_path = cleaned.path
            except Exception:
                cleaned_path = None
            if cleaned_path and os.path.exists(cleaned_path):
                img_path = cleaned_path
        if img_path is None and capture.image:
            img_path = capture.image.path
        if img_path and os.path.exists(img_path):
            img = ImageReader(img_path)
            img_w, img_h = img.getSize()
            max_w = width - 144
            scale = min(max_w / img_w if img_w > 0 else 1, 1.0)
            draw_w = img_w * scale
            draw_h = img_h * scale
            c.drawImage(img, 72, y - draw_h, width=draw_w, height=draw_h)
            y -= draw_h + 16
    except Exception:
        pass
    c.setFont('Helvetica', 10)
    text = capture.extracted_text if capture.extracted_text and capture.extracted_text.strip() else '(No text extracted)'
    text_obj = c.beginText(72, y)
    text_obj.setFont('Helvetica', 10)
    for line in text.splitlines() or ['']:
        text_obj.textLine(line)
        y -= 12
        if y < 72:
            c.drawText(text_obj)
            c.showPage()
            text_obj = c.beginText(72, height - 72)
            y = height - 72
    c.drawText(text_obj)
    c.save()
    pdf_bytes = buffer.getvalue()
    buffer.close()
    return pdf_bytes
