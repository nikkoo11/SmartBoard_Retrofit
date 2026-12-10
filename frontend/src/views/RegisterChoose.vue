<script setup>
import { Monitor, GraduationCap, BookOpen, ChevronRight } from 'lucide-vue-next'
</script>

<template>
  <div class="choose-page">
    <div class="choose-card">
      <!-- App brand -->
      <div class="choose-brand">
        <div class="choose-brand-icon" aria-hidden="true">
          <Monitor :size="20" />
        </div>
        <div class="choose-brand-name">Whiteboard Retrofit</div>
      </div>

      <!-- Heading -->
      <h2 class="choose-heading">Create your account</h2>
      <p class="choose-sub">Select the type of account you want to register.</p>

      <!-- Role cards -->
      <div class="role-cards">
        <router-link to="/register/student" class="role-card">
          <div class="role-icon" aria-hidden="true">
            <GraduationCap :size="20" />
          </div>
          <div class="role-info">
            <h3 class="role-title">Student</h3>
            <p class="role-desc">Join a class section using an enrollment code from your teacher.</p>
          </div>
          <ChevronRight :size="18" class="role-arrow" aria-hidden="true" />
        </router-link>

        <router-link to="/register/teacher" class="role-card teacher-card">
          <div class="role-icon" aria-hidden="true">
            <BookOpen :size="20" />
          </div>
          <div class="role-info">
            <div class="role-title-row">
              <h3 class="role-title">Teacher</h3>
              <span class="role-badge">Requires admin approval</span>
            </div>
            <p class="role-desc">Manage classes, capture sessions, and share whiteboard notes.</p>
          </div>
          <ChevronRight :size="18" class="role-arrow" aria-hidden="true" />
        </router-link>
      </div>

      <!-- Navigation links -->
      <div class="choose-note">
        <p>Already have an account? <router-link to="/login">Log in</router-link></p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.choose-page {
  min-height: 100vh;
  width: 100%;
  margin: 0;
  padding: 24px;
  display: flex;
  align-items: center;
  justify-content: center;
  background: #f5f7fb;
  color: #172b4d;
  overflow-y: auto;
  --bg: #f8fafc;
  --panel: #ffffff;
  --panel2: #f8fafc;
  --input-bg: #ffffff;
  --border: #e2e8f0;
  --border-strong: #cbd5e1;
  --accent: #1e3a8a;
  --accent-h: #1e40af;
  --on-accent: #ffffff;
  --text: #172b4d;
  --muted: #64748b;
  --warning: #b45309;
  --warning-text: #7a4f05;
  --shadow-modal: 0 1px 3px rgba(23, 43, 77, 0.08), 0 1px 2px rgba(23, 43, 77, 0.04);
  --radius: .5rem;
  --radius-lg: .75rem;
}

.choose-card {
  width: 100%;
  max-width: 420px;
  margin: 0 auto;
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  padding: 2rem 1.75rem;
  box-shadow: var(--shadow-modal);
}

.choose-brand {
  display: flex;
  align-items: center;
  gap: .75rem;
  justify-content: center;
  margin-bottom: 1.25rem;
}

.choose-brand-icon {
  width: 40px;
  height: 40px;
  background: var(--accent);
  color: var(--on-accent);
  border-radius: .75rem;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.choose-brand-name {
  font-size: 1.125rem;
  font-weight: 700;
  color: var(--text);
  letter-spacing: -.02em;
  line-height: 1.2;
}

.choose-heading {
  font-size: 1.25rem;
  font-weight: 650;
  color: var(--text);
  margin: 0 0 .25rem;
  text-align: center;
  letter-spacing: -.015em;
}

.choose-sub {
  font-size: .875rem;
  color: var(--muted);
  margin: 0 0 1.5rem;
  text-align: center;
}

.role-cards {
  display: flex;
  flex-direction: column;
  gap: .75rem;
  margin-bottom: 1.25rem;
}

.role-card {
  display: flex;
  align-items: center;
  gap: .875rem;
  min-height: 44px;
  padding: 1rem;
  background: var(--panel2);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  text-decoration: none;
  color: inherit;
  transition: border-color .15s, background .15s;
}

.role-card:hover {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 5%, transparent);
  text-decoration: none;
}

.role-card.teacher-card:hover {
  border-color: var(--warning);
  background: color-mix(in srgb, var(--warning) 5%, transparent);
}

.role-icon {
  width: 40px;
  height: 40px;
  background: var(--accent);
  color: var(--on-accent);
  border-radius: .75rem;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.role-card.teacher-card .role-icon {
  background: var(--warning);
}

.role-info {
  flex: 1;
  min-width: 0;
}

.role-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: .5rem;
  margin-bottom: .2rem;
}

.role-title {
  font-size: 1rem;
  font-weight: 600;
  color: var(--text);
  margin: 0 0 .2rem;
}

.role-title-row .role-title {
  margin-bottom: 0;
}

.role-desc {
  font-size: .8125rem;
  color: var(--muted);
  margin: 0;
  line-height: 1.4;
}

.role-badge {
  font-size: .7rem;
  font-weight: 600;
  color: var(--warning-text);
  background: color-mix(in srgb, var(--warning) 10%, transparent);
  border: 1px solid color-mix(in srgb, var(--warning) 35%, transparent);
  border-radius: var(--radius);
  padding: .15rem .5rem;
  white-space: nowrap;
}

.role-arrow {
  color: var(--muted);
  flex-shrink: 0;
}

.choose-note {
  margin-top: 1.25rem;
  padding-top: 1rem;
  border-top: 1px solid var(--border);
  text-align: center;
  font-size: .8125rem;
  color: var(--muted);
}

.choose-note p { margin: 0; }

.choose-note a {
  color: var(--accent);
  text-decoration: underline;
  text-underline-offset: 2px;
  font-weight: 500;
}

.choose-note a:hover { color: var(--accent-h); }

@media (max-width: 768px) {
  .choose-page {
    align-items: stretch;
    justify-content: flex-start;
  }
  .choose-card {
    max-width: none;
    border: none;
    border-radius: 0;
    box-shadow: none;
    padding: 1.5rem 1rem;
  }
}
</style>
