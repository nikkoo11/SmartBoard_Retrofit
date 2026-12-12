"""Extract the text layer of SmartBoard archives, never OCR or live capture data."""

import base64
from io import BytesIO
import zlib

from django.conf import settings
from pypdf import PdfReader
from pypdf.generic import ContentStream, DecodedStreamObject, StreamObject
from reportlab.pdfbase.rl_codecs import RL_Codecs

from .service import AssistantError

MAX_PAGES = 128
MAX_PAGE_STREAM = 256 * 1024
MAX_TOTAL_STREAM = 2 * 1024 * 1024
MAX_CHARS = 64_000
PLACEHOLDER = '(No text extracted)'


def _too_large():
    return AssistantError(413, 'This lesson exceeds the text extraction limit.')


def _page_data(stream, limit):
    """Decode only generator-supported filters, with a cap *during* inflation."""
    filters = stream.get('/Filter', [])
    if isinstance(filters, str):
        filters = [filters]
    # Read the encoded stream rather than letting get_data() inflate it first.
    data = StreamObject.get_data(stream)
    if filters and filters[0] == '/ASCII85Decode':
        data = base64.a85decode(data, adobe=True)
        filters = filters[1:]
    if filters == ['/FlateDecode']:
        inflater = zlib.decompressobj()
        data = inflater.decompress(data, limit + 1)
        if len(data) <= limit and not inflater.eof:
            raise ValueError('Incomplete page stream')
    elif filters:
        raise ValueError('Unexpected archive compression')
    if len(data) > limit:
        raise _too_large()
    return data


def _text_objects(page, reader, budget):
    """Yield positioned ReportLab text objects, preserving explicit textLine advances."""
    stream = page.get('/Contents')
    if stream is None:
        return
    data = _page_data(stream.get_object(), min(MAX_PAGE_STREAM, budget[0]))
    budget[0] -= len(data)
    decoded = DecodedStreamObject()
    decoded.set_data(data)
    ops = ContentStream(decoded, reader, forced_encoding='latin1')
    resources = page['/Resources']
    fonts = resources['/Font'] if '/Font' in resources else {}
    name, size = None, 0
    for args, op in ops.operations:
        if op == b'BT':
            pos, lines, fragments = None, [], []
        elif op == b'Tf':
            name = str(fonts[args[0]]['/BaseFont'])
            size = float(args[1])
        elif op == b'Tm':
            pos = tuple(args[-2:])
            initial = name, size
        elif op == b'Tj':
            codec = {'/Symbol': 'symbol', '/ZapfDingbats': 'zapfdingbats'}.get(name, 'winansi')
            fragments.append(args[0].encode('latin1').decode(codec))
        elif op == b'T*':
            lines.append(''.join(fragments))
            fragments.clear()
        elif op == b'ET' and pos is not None:
            if fragments:
                lines.append(''.join(fragments))
            if lines:
                yield pos, initial, lines
        elif op in (b'TJ', b"'", b'"', b'Td', b'TD'):
            raise ValueError('Unsupported text layout')


def extract_lesson_text(pdf_bytes):
    """Accept only the bytes returned by read_lesson after document authorization.

    A whole capture equal to the generated placeholder is ambiguous in archived
    PDFs and is intentionally skipped. Never remove that phrase from a larger block.
    """
    if len(pdf_bytes) > settings.ASSISTANT_PDF_BYTES:
        raise _too_large()
    RL_Codecs.register()
    blocks = []
    lines = []
    total = 0
    budget = [MAX_TOTAL_STREAM]
    report = None

    def finish_capture():
        block = '\n'.join(lines)
        if block.strip() and block != PLACEHOLDER:
            blocks.append(block)
        lines.clear()

    try:
        reader = PdfReader(BytesIO(pdf_bytes), strict=True)
        if reader.is_encrypted:
            raise AssistantError(422, 'Encrypted lesson PDFs are not supported.')
        tree = reader.root_object['/Pages']
        if tree['/Count'] > MAX_PAGES or len(tree['/Kids']) > MAX_PAGES:
            raise _too_large()
        # Both archive writers emit flat page trees. Do not flatten arbitrary
        # nested trees based solely on an untrusted declared page count.
        if tree['/Count'] != len(tree['/Kids']) or any(
            ref.get_object().get('/Type') != '/Page' for ref in tree['/Kids']
        ):
            raise ValueError('Unexpected archive page tree')
        for index, page in enumerate(reader.pages):
            for (x, y), (font, size), text in _text_objects(page, reader, budget):
                if report is None:
                    if index == 0 and (x, y, font, size) == (72, 720, '/Helvetica-Bold', 16):
                        if text in (['SmartBoard Session Report'], ['SmartBoard Capture Report']):
                            report = text[0]
                            continue
                    raise ValueError('Unknown archive layout')
                if index == 0 and size == 12 and x == 72 and y in (690, 672, 654, 636):
                    continue
                if report == 'SmartBoard Session Report':
                    if font == '/Helvetica-Oblique' and size in (9, 10):
                        finish_capture()
                        continue
                    if size == 8 and y == 36:
                        continue
                # Continuation pages reset the canvas to its default 12-point font.
                if x != 72 or not (size == 10 or (index and y == 720 and size == 12)):
                    raise ValueError('Unexpected lesson layout')
                total += sum(len(line) + 1 for line in text)
                if total > MAX_CHARS:
                    raise _too_large()
                lines.extend(text)
        finish_capture()
    except AssistantError:
        raise
    except Exception:
        raise AssistantError(422, 'The selected lesson PDF could not be read.') from None
    if not blocks:
        raise AssistantError(422, 'The selected lesson contains no readable lesson text.')
    result = '\n\n'.join(blocks)
    if len(result) > MAX_CHARS:
        raise _too_large()
    return result
