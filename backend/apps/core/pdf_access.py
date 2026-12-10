from .models import PdfDocument
from .permissions import is_admin


def visible_pdfs(user):
    """Single access policy for listing, downloading, and studying lesson PDFs."""
    qs = PdfDocument.objects.select_related('session', 'session__course').order_by('-created_at')
    if not (user and user.is_authenticated):
        return qs.none()
    if is_admin(user):
        return qs
    profile = getattr(user, 'student_profile', None)
    if profile:
        if profile.course_id is None:
            return qs.none()
        return qs.filter(session__course_id=profile.course_id)
    return qs.filter(session__owner=user)
