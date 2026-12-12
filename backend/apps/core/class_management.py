from django.db import IntegrityError, transaction
from django.db.models import Count, Prefetch
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from .models import Course, SectionEnrollmentCode, StudentProfile, TeacherProfile
from .permissions import IsAdminRole, role_of


class ManagingProfessor(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_active and role_of(request.user) == 'teacher'


def assigned_classes(user):
    return Course.objects.filter(assigned_professor__user=user,
                                 assigned_professor__approval_status='approved',
                                 assigned_professor__user__is_active=True)


@api_view(['GET'])
@permission_classes([IsAdminRole])
def assignment_candidates(request):
    criteria = Course._meta.get_field('assigned_professor').get_limit_choices_to()
    rows = TeacherProfile.objects.filter(**criteria).order_by('user__username')
    return Response([{'id': pk, 'username': name} for pk, name in rows.values_list('pk', 'user__username')])


def code_info(code):
    if code is None:
        return None
    return {'id': code.pk, 'value': code.code, 'valid': code.is_valid(),
            'max_uses': code.max_uses, 'use_count': code.use_count, 'expires_at': code.expires_at}


@api_view(['GET'])
@permission_classes([ManagingProfessor])
@transaction.atomic
def my_classes(request):
    # Keep the assignment stable across the count and code-prefetch queries.
    ids = list(assigned_classes(request.user).order_by('pk').select_for_update(of=('self',)).values_list('pk', flat=True))
    codes = SectionEnrollmentCode.objects.filter(is_active=True).order_by('-pk')
    classes = Course.objects.filter(pk__in=ids).annotate(student_count=Count('student_enrollments')).prefetch_related(
        Prefetch('enrollment_codes', queryset=codes, to_attr='active_codes')).order_by('code', 'section', 'pk')
    return Response([{
        'id': course.pk, 'code': course.code, 'name': course.name, 'section': course.section,
        'year_level': course.year_level, 'student_count': course.student_count,
        'enrollment_code': code_info(next(iter(course.active_codes), None)),
    } for course in classes])


@api_view(['GET'])
@permission_classes([ManagingProfessor])
@transaction.atomic
def class_students(request, pk):
    course = get_object_or_404(assigned_classes(request.user).select_for_update(of=('self',)), pk=pk)
    students = StudentProfile.objects.filter(enrollments__course=course).order_by('user__username')
    return Response([{'username': name, 'student_id': student_id}
                     for name, student_id in students.values_list('user__username', 'student_id')])


class CodeRequest(serializers.Serializer):
    # A null id requests initial generation. A current id confirms rotation.
    previous_id = serializers.IntegerField(allow_null=True, min_value=1)
    max_uses = serializers.IntegerField(min_value=1, max_value=2147483647)
    expires_at = serializers.DateTimeField(allow_null=True)

    def validate_expires_at(self, value):
        if value is not None and value <= timezone.now():
            raise serializers.ValidationError('Choose a future expiration.')
        return value


@api_view(['POST'])
@permission_classes([ManagingProfessor])
@transaction.atomic
def change_code(request, pk):
    course = get_object_or_404(assigned_classes(request.user).select_for_update(of=('self',)), pk=pk)
    payload = CodeRequest(data=request.data)
    payload.is_valid(raise_exception=True)
    fields = payload.validated_data
    active = course.enrollment_codes.filter(is_active=True)
    current_id = active.order_by('-pk').values_list('pk', flat=True).first()
    if current_id != fields['previous_id']:
        return Response({'detail': 'The code changed. Refresh your classes before trying again.'}, status=409)
    active.update(is_active=False)
    for attempt in range(3):
        try:
            with transaction.atomic():
                code = SectionEnrollmentCode.objects.create(course=course, teacher=request.user,
                    max_uses=fields['max_uses'], expires_at=fields['expires_at'])
            return Response(code_info(code), status=201)
        except IntegrityError as exc:
            if getattr(exc.__cause__, 'sqlstate', None) != '23505':
                raise
    transaction.set_rollback(True)
    return Response({'detail': 'Could not generate a unique code. Please try again.'}, status=503)
