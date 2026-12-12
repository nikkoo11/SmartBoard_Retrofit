from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
from pypdf import PdfWriter
from reportlab.pdfgen.canvas import Canvas
from reportlab.lib.utils import ImageReader
from PIL import Image

from apps.core.pdf_service import build_capture_pdf, build_session_pdf
from . import pdf_text
from .service import AssistantError, read_lesson


@override_settings(ASSISTANT_PDF_BYTES=8 * 1024**2)
class ArchiveExtractionTests(SimpleTestCase):
    def setUp(self):
        self.session = SimpleNamespace(course=SimpleNamespace(code='X', name='Admin'),
                                       title='Private metadata', date='today', status='done')

    def capture(self, text, reviewed=True):
        return SimpleNamespace(session=self.session, text_reviewed=reviewed,
                               extracted_text=text, image=None)

    def assert_error(self, data, status, message):
        with self.assertRaises(AssistantError) as cm:
            pdf_text.extract_lesson_text(data)
        self.assertEqual(cm.exception.status, status)
        self.assertIn(message, str(cm.exception))

    def test_session_order_and_whole_block_ambiguity(self):
        first = 'Status: corrected\n\nx² + y = 3'
        last = 'Page 1\n(No text extracted)\nCourse: literal'
        captures = [self.capture(first), self.capture('', False),
                    self.capture('(No text extracted)'), self.capture(last)]
        data = build_session_pdf(self.session, captures)
        captures[0].extracted_text = 'edited after archival'
        archived = SimpleNamespace(file=SimpleNamespace(open=lambda mode: BytesIO(data)))
        self.assertEqual(pdf_text.extract_lesson_text(read_lesson(archived)), first + '\n\n' + last)

    def test_both_formats_across_page_breaks(self):
        text = '\n'.join(f'Line {n}: α + 2 = 4' for n in range(100))
        cap = self.capture(text)
        for data in (build_session_pdf(self.session, [cap]), build_capture_pdf(cap)):
            self.assertEqual(pdf_text.extract_lesson_text(data), text)

    def test_capture_embedded_phrase(self):
        text = 'Example: (No text extracted)\n\nPage 1'
        self.assertEqual(pdf_text.extract_lesson_text(build_capture_pdf(self.capture(text))), text)

    def test_image_captions_do_not_remove_identical_lesson_lines(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'board.png'
            Image.new('RGB', (64, 32)).save(path)
            text = 'Cleaned image (gentle)\nOriginal image (not cleaned)'
            cap = self.capture(text)
            cap.image = SimpleNamespace(path=path)
            for cleaned in (None, cap.image):
                cap.cleaned_image = cleaned
                for data in (build_capture_pdf(cap), build_session_pdf(self.session, [cap])):
                    self.assertEqual(pdf_text.extract_lesson_text(data), text)

    def test_no_content(self):
        for text in ('', '(No text extracted)'):
            cap = self.capture(text)
            for data in (build_capture_pdf(cap), build_session_pdf(self.session, [cap])):
                self.assert_error(data, 422, 'no readable lesson text')
        out = BytesIO()
        canvas = Canvas(out)
        canvas.drawImage(ImageReader(Image.new('RGB', (4, 4))), 72, 100)
        canvas.save()
        self.assert_error(out.getvalue(), 422, 'no readable lesson text')

    def test_invalid_and_encrypted(self):
        self.assert_error(b'%PDF-1.4\nbroken\n%%EOF', 422, 'could not be read')
        writer = PdfWriter()
        writer.add_blank_page(width=612, height=792)
        writer.encrypt('test-password')
        out = BytesIO()
        writer.write(out)
        self.assert_error(out.getvalue(), 422, 'Encrypted')

    def test_limits_fail_without_partial_results(self):
        data = build_capture_pdf(self.capture('many characters'))
        with override_settings(ASSISTANT_PDF_BYTES=len(data) - 1):
            self.assert_error(data, 413, 'limit')
        for name in ('MAX_CHARS', 'MAX_PAGE_STREAM', 'MAX_TOTAL_STREAM', 'MAX_PAGES'):
            with self.subTest(limit=name), patch.object(pdf_text, name, 0):
                self.assert_error(data, 413, 'limit')
