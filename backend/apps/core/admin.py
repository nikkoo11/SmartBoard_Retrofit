from django.contrib import admin
from .models import Course, CourseMeeting, LessonSession


class CourseMeetingInline(admin.TabularInline):
    model = CourseMeeting
    extra = 1


@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    def has_delete_permission(self, request, obj=None):
        return not (obj and obj.sessions.filter(status='cancelled').exists()) and super().has_delete_permission(request, obj)

    def get_readonly_fields(self, request, obj=None):
        return () if request.user.is_superuser else ('assigned_professor',)

    list_display = ('code', 'name', 'section')
    inlines = [CourseMeetingInline]


@admin.register(LessonSession)
class LessonSessionAdmin(admin.ModelAdmin):
    readonly_fields = ('status', 'cancelled_at', 'cancelled_by')

    def has_change_permission(self, request, obj=None):
        return not (obj and obj.status == 'cancelled') and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not (obj and obj.status == 'cancelled') and super().has_delete_permission(request, obj)

    list_display = ('title', 'course', 'date', 'status', 'started_at', 'ended_at')
    list_filter = ('status', 'course')
