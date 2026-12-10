from django.contrib import admin
from django.http import Http404
from django.urls import path, include, re_path
from django.conf import settings
from django.views.static import serve as _serve
from apps.assistant.views import ask


def protected_media_serve(request, path, **kwargs):
    """Serve media files but block direct access to PDFs.

    PDFs must only be accessed through the authenticated
    /api/pdfs/<id>/download/ endpoint which enforces role-based
    authorization. Other media types (images, etc.) continue to be
    served directly during development.
    """
    if path.startswith('pdfs/'):
        raise Http404()
    return _serve(request, path, **kwargs)


urlpatterns = [
    path('api/assistant/ask/', ask, name='assistant-ask'),
    path('admin/', admin.site.urls),
    path('api/', include('apps.documents.urls')),
    path('api/', include('apps.core.urls')),
]

if settings.DEBUG:
    urlpatterns += [
        re_path(r'^media/(?P<path>.*)$', protected_media_serve,
                {'document_root': settings.MEDIA_ROOT}),
    ]
