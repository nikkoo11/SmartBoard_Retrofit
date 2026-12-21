from django.urls import path
from apps.documents.views import health
from apps.core.views import csrf_token
from apps.core import mobile_auth
from apps.core import board_association
from django.conf import settings

urlpatterns = [
    path("api/health/", health),
    path("api/csrf-token/", csrf_token),
    path("api/auth/login/", mobile_auth.sign_in),
    path("api/auth/me/", mobile_auth.current),
    path("api/my-classes/", mobile_auth.my_classes),
    path("api/auth/logout/", mobile_auth.sign_out),
]

if settings.BOARD_IDENTITY_ENABLED:
    urlpatterns += [
        path(f"api/controller/association/{action}/", view)
        for action, view in board_association.VIEWS.items()
    ]
