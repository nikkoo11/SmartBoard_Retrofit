from rest_framework.routers import DefaultRouter
from django.urls import path, include
from .mobile_controller import ControllerStatus, IssueTicket, RedeemTicket
from .views import (CourseViewSet, CourseMeetingViewSet, LessonSessionViewSet, CaptureViewSet, PdfDocumentViewSet,
                    device_status, device_capture, device_end_session, device_finalize, device_retry_processing, device_processing_status,
                    device_capture_request, device_capture_commands, device_capture_command_claim, camera_claim,
                    device_capture_command_complete, device_capture_command_fail,
                    auth_login, auth_logout, auth_me, auth_register_student, auth_register_teacher, student_join_section,
                    notification_list, notification_unread_count, notification_mark_read, notification_mark_all_read,
                    csrf_token, device_info)
from .teacher_admin import TeacherViewSet
from . import google_oidc
from .class_management import assignment_candidates, my_classes, class_students, change_code
from .registration_admin import RegistrationCodeViewSet
from .teacher_approval_admin import TeacherApprovalViewSet

router = DefaultRouter()
router.register(r'courses', CourseViewSet)
router.register(r'meetings', CourseMeetingViewSet)
router.register(r'sessions', LessonSessionViewSet)
router.register(r'captures', CaptureViewSet)
router.register(r'pdfs', PdfDocumentViewSet)
router.register(r'teachers', TeacherViewSet, basename='teacher')
router.register(r'registration-codes', RegistrationCodeViewSet, basename='registration-code')
router.register(r'teacher-approvals', TeacherApprovalViewSet, basename='teacher-approval')

urlpatterns = [
    path('controller/lessons/<int:lesson_id>/status/', ControllerStatus.as_view()),
    path('controller/tickets/', IssueTicket.as_view()),
    path('controller/redeem/', RedeemTicket.as_view()),
    path('auth/google/status/', google_oidc.status),
    path('auth/google/start/', google_oidc.start),
    path('auth/google/link/', google_oidc.link),
    path('auth/google/callback/', google_oidc.callback),
    path('assignment-candidates/', assignment_candidates),
    path('my-classes/', my_classes),
    path('my-classes/<int:pk>/students/', class_students),
    path('my-classes/<int:pk>/code/', change_code),
    path('', include(router.urls)),
    path('device/status/', device_status, name='device-status'),
    path('device/capture/', device_capture, name='device-capture'),
    path('device/capture-request/', device_capture_request, name='device-capture-request'),
    path('device/capture-commands/', device_capture_commands, name='device-capture-commands'),
    path('device/capture-commands/claim-next/', camera_claim, name='camera-claim'),
    path('device/capture-commands/<uuid:command_id>/claim/', device_capture_command_claim, name='device-capture-command-claim'),
    path('device/capture-commands/<uuid:command_id>/complete/', device_capture_command_complete, name='device-capture-command-complete'),
    path('device/capture-commands/<uuid:command_id>/fail/', device_capture_command_fail, name='device-capture-command-fail'),
    path('device/end-session/', device_end_session, name='device-end-session'),
    path('device/finalize/', device_finalize, name='device-finalize'),
    path('device/retry-processing/', device_retry_processing, name='device-retry-processing'),
    path('device/processing-status/', device_processing_status, name='device-processing-status'),
    path('device/info/', device_info, name='device-info'),
    path('auth/login/', auth_login, name='auth-login'),
    path('auth/register/student/', auth_register_student, name='auth-register-student'),
    path('auth/register/teacher/', auth_register_teacher, name='auth-register-teacher'),
    path('student/join-section/', student_join_section, name='student-join-section'),
    path('notifications/unread-count/', notification_unread_count, name='notification-unread-count'),
    path('notifications/mark-all-read/', notification_mark_all_read, name='notification-mark-all-read'),
    path('notifications/<int:notification_id>/mark-read/', notification_mark_read, name='notification-mark-read'),
    path('notifications/', notification_list, name='notification-list'),
    path('auth/logout/', auth_logout, name='auth-logout'),
    path('auth/me/', auth_me, name='auth-me'),
    path('csrf-token/', csrf_token, name='csrf-token'),
]
