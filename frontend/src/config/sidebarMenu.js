import {
  LayoutDashboard,
  UserCheck,
  BookOpen,
  Calendar,
  FileText,
  Bell,
  Settings,
  Camera,
  PlusCircle,
  Bot,
} from 'lucide-vue-next'

/**
 * Role-based sidebar navigation configurations.
 * Only existing routes in router/index.js are linked.
 * Logout is rendered separately in the sidebar footer.
 */
export const SIDEBAR_MENUS = {
  admin: [
    { key: 'dashboard', label: 'Dashboard', icon: LayoutDashboard, to: '/admin' },
    { key: 'teacher-approvals', label: 'Professor Approvals', icon: UserCheck, to: '/admin/teacher-approvals' },
    { key: 'courses', label: 'Courses & Sections', icon: BookOpen, to: '/courses' },
    { key: 'sessions', label: 'Lesson Sessions', icon: Calendar, to: '/sessions' },
    { key: 'pdfs', label: 'PDF Records', icon: FileText, to: '/archive' },
    { key: 'notifications', label: 'Notifications', icon: Bell, action: 'notifications' },
    { key: 'settings', label: 'Settings', icon: Settings, to: '/settings' },
  ],
  teacher: [
    { key: 'dashboard', label: 'Dashboard', icon: LayoutDashboard, to: '/teacher' },
    { key: 'classes', label: 'My Classes', icon: BookOpen, to: '/my-classes' },
    { key: 'capture', label: 'Capture & Review', icon: Camera, to: '/capture' },
    { key: 'sessions', label: 'My Lesson Sessions', icon: Calendar, to: '/sessions' },
    { key: 'pdfs', label: 'PDF Archive', icon: FileText, to: '/archive' },
    { key: 'courses', label: 'Course Catalog', icon: BookOpen, to: '/courses' },
    { key: 'notifications', label: 'Notifications', icon: Bell, action: 'notifications' },
  ],
  student: [
    { key: 'dashboard', label: 'Dashboard', icon: LayoutDashboard, to: '/student' },
    { key: 'section', label: 'My Section / Join Section', icon: PlusCircle, to: '/student#my-section' },
    { key: 'pdfs', label: 'Learning Materials', icon: FileText, to: '/archive' },
    { key: 'assistant', label: 'AI Study Assistant', icon: Bot, to: '/assistant' },
    { key: 'notifications', label: 'Notifications', icon: Bell, action: 'notifications' },
  ],
}

export function getSidebarMenu(role) {
  if (role && Object.prototype.hasOwnProperty.call(SIDEBAR_MENUS, role)) {
    return SIDEBAR_MENUS[role]
  }
  return []
}
