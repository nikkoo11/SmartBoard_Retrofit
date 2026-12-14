import { createRouter, createWebHistory } from 'vue-router'
import Dashboard from '../views/Overview.vue'
import Login from '../views/Login.vue'
import Account from '../views/Account.vue'
import { checkGoogleAvailability } from '../composables/useGoogleAvailability.js'
import RegisterChoose from '../views/RegisterChoose.vue'
import RegisterStudent from '../views/RegisterStudent.vue'
import RegisterTeacher from '../views/RegisterTeacher.vue'
import StudentDashboard from '../views/StudentDashboard.vue'
import StudentClasses from '../views/StudentClasses.vue'
import TeacherDashboard from '../views/TeacherDashboard.vue'
import MyClasses from '../views/MyClasses.vue'
import AdminDashboard from '../views/AdminDashboard.vue'
import TeacherApprovals from '../views/TeacherApprovals.vue'
import Courses from '../views/Courses.vue'
import LessonSessions from '../views/LessonSessions.vue'
import SessionDetail from '../views/SessionDetail.vue'
import WhiteboardCapture from '../views/WhiteboardCapture.vue'
import PdfArchive from '../views/PdfArchive.vue'
import AiAssistant from '../views/AiAssistant.vue'
import PendingTeacher from '../views/PendingTeacher.vue'
import RejectedTeacher from '../views/RejectedTeacher.vue'
import Settings from '../views/Settings.vue'
import HelpSupport from '../views/HelpSupport.vue'
import { useAuth } from '../composables/useAuth.js'

// meta.roles lists who may open a page. A page without meta.roles is open to
// any logged-in user. This only improves navigation: the backend still
// decides what each account can really see or change.
const routes = [
  { path: '/', redirect: '/dashboard' },
  { path: '/login', component: Login, meta: { public: true } },
  { path: '/account', component: Account },
  { path: '/register', component: RegisterChoose, meta: { public: true } },
  { path: '/register/student', component: RegisterStudent, meta: { public: true } },
  { path: '/register/teacher', component: RegisterTeacher, meta: { public: true } },
  // Role-specific dashboards
  { path: '/dashboard', component: Dashboard, meta: { roles: ['admin', 'teacher'] } },
  { path: '/student', component: StudentDashboard, meta: { roles: ['student'] } },
  { path: '/student/classes', component: StudentClasses, meta: { roles: ['student'] } },
  { path: '/teacher', component: TeacherDashboard, meta: { roles: ['teacher'] } },
  { path: '/my-classes', component: MyClasses, meta: { roles: ['teacher'] } },
  { path: '/admin', component: AdminDashboard, meta: { roles: ['admin'] } },
  { path: '/admin/teacher-approvals', component: TeacherApprovals, meta: { roles: ['admin'] } },
  { path: '/courses', component: Courses },
  { path: '/sessions', component: LessonSessions, meta: { roles: ['admin', 'teacher'] } },
  { path: '/sessions/:id', component: SessionDetail, meta: { roles: ['admin', 'teacher'] } },
  { path: '/capture', component: WhiteboardCapture, meta: { roles: ['admin', 'teacher'] } },
  { path: '/archive', component: PdfArchive },
  { path: '/assistant', component: AiAssistant, meta: { roles: ['student'] } },
  { path: '/settings', component: Settings, meta: { roles: ['admin'] } },
  { path: '/help', component: HelpSupport },
  { path: '/pending-approval', component: PendingTeacher },
  { path: '/application-rejected', component: RejectedTeacher },
]

const router = createRouter({ history: createWebHistory(), routes })

let hydrationPromise = null
function ensureHydrated() {
  const { hydrate } = useAuth()
  if (!hydrationPromise) {
    hydrationPromise = hydrate().catch(() => null)
  }
  return hydrationPromise
}

function isInternalRedirect(value) {
  return typeof value === 'string' && value.startsWith('/') && !value.startsWith('//') && value !== '/login'
}

const VALID_ROLES = new Set(['admin', 'teacher', 'student'])

function rolePath(role, teacherApprovalStatus) {
  if (VALID_ROLES.has(role)) {
    if (role === 'admin') return '/admin'
    if (role === 'teacher') return '/teacher'
    if (role === 'student') return '/student'
  }
  // Authenticated but no approved role: route to informational pages
  // for pending or rejected teachers, or fail safely to login.
  if (teacherApprovalStatus === 'pending') return '/pending-approval'
  if (teacherApprovalStatus === 'rejected') return '/application-rejected'
  // Invalid, missing, or unknown role: safe fallback to login, never /dashboard.
  return '/login'
}

const PUBLIC_ROUTES = new Set(['/login', '/register', '/register/student', '/register/teacher', '/pending-approval', '/application-rejected'])
const GUEST_ONLY_ROUTES = new Set(['/login', '/register', '/register/student', '/register/teacher'])

router.beforeEach(async (to) => {
  if (to.path === '/student' && to.hash === '#my-section') return { path: '/student/classes', replace: true }
  await ensureHydrated()
  const { isAuthenticated, role, teacherApprovalStatus } = useAuth()

  // Public routes: no authentication required.
  if (PUBLIC_ROUTES.has(to.path)) {
    if (isAuthenticated.value && to.path === '/login' && to.query.google === 'not_completed') {
      return { path: '/account', query: { google: 'not_completed' }, replace: true }
    }
    if (isAuthenticated.value && GUEST_ONLY_ROUTES.has(to.path)) {
      const redirect = to.path === '/login' ? to.query.redirect : null
      const target = isInternalRedirect(redirect) ? redirect : rolePath(role.value, teacherApprovalStatus.value)
      return target === to.path ? true : target
    }
    return true
  }

  if (!isAuthenticated.value) {
    return { path: '/login', query: { redirect: to.fullPath } }
  }

  // Role guard: send users to their own role dashboard, block wrong-role access.
  if (to.path === '/account' && !await checkGoogleAvailability()) {
    return { path: rolePath(role.value, teacherApprovalStatus.value), replace: true }
  }
  const allowedRoles = to.meta && to.meta.roles
  if (allowedRoles && !allowedRoles.includes(role.value)) {
    return rolePath(role.value, teacherApprovalStatus.value)
  }

  // Generic dashboard: redirect to the user's role-specific dashboard.
  if (to.path === '/dashboard') {
    return rolePath(role.value, teacherApprovalStatus.value)
  }

  return true
})

router.onError((err) => {
  console.error('[SmartBoard] router error', err)
  const msg = String(err && err.message ? err.message : err)
  const isImportError = /Failed to fetch dynamically imported module|error loading dynamically imported module|Importing a module script failed/i.test(msg)
  if (isImportError) {
    try {
      if (sessionStorage.getItem('smartboard_reload_attempted') === '1') return
      sessionStorage.setItem('smartboard_reload_attempted', '1')
    } catch (e) {}
    window.location.reload()
  }
})

router.afterEach(() => {
  try { sessionStorage.removeItem('smartboard_reload_attempted') } catch (e) {}
})

export default router
