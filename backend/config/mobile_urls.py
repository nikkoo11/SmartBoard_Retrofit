from django.urls import path
from apps.documents.views import health
from apps.core.views import csrf_token
from apps.core import mobile_auth
from apps.core import board_association, qr_views
from django.conf import settings

urlpatterns = [
    path("api/health/", health),
    path("api/csrf-token/", csrf_token),
    path("api/auth/login/", mobile_auth.sign_in),
    path("api/auth/me/", mobile_auth.current),
    path("api/my-classes/", mobile_auth.my_classes),
    path("api/auth/logout/", mobile_auth.sign_out),
]

if qr_views.enabled():
    urlpatterns.append(path(qr_views.CLAIM.lstrip('/'), qr_views.claim))
    urlpatterns += [
        path(route.lstrip('/'), qr_views.board, {'action': action})
        for route, action in qr_views.ROUTES.items()
    ]

if settings.BOARD_IDENTITY_ENABLED:
    urlpatterns += [
        path(f"api/controller/association/{action}/", view)
        for action, view in board_association.VIEWS.items()
    ]
