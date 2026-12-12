from time import monotonic

from django.conf import settings
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.decorators import api_view, parser_classes, permission_classes, throttle_classes
from rest_framework.parsers import JSONParser
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle

from apps.core.pdf_access import visible_pdfs
from apps.core.permissions import role_of
from apps.core.serializers import PdfDocumentSerializer
from . import service


class StudentOnly(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_active and role_of(request.user) == 'student'


class StudyThrottle(UserRateThrottle):
    scope = 'study_assistant'

    def get_rate(self):
        return f'{settings.ASSISTANT_REQUESTS_PER_MINUTE}/min'


class QuestionSerializer(serializers.Serializer):
    pdf_id = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    question = serializers.CharField(max_length=settings.ASSISTANT_QUESTION_CHARS)


@api_view(['POST'])
@permission_classes([IsAuthenticated, StudentOnly])
@throttle_classes([StudyThrottle])
@parser_classes([JSONParser])
def ask(request):
    started = monotonic()
    payload = QuestionSerializer(data=request.data)
    payload.is_valid(raise_exception=True)
    fields = payload.validated_data
    pdf = get_object_or_404(visible_pdfs(request.user), pk=fields['pdf_id'])
    try:
        answer = service.answer_question(service.read_lesson(pdf), fields['question'], started=started)
    except service.AssistantError as exc:
        return Response({'detail': str(exc)}, status=exc.status)
    source = PdfDocumentSerializer(pdf, context={'request': request}).data
    return Response({'answer': answer, 'source': source})
