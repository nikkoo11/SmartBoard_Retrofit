<template>
  <section class="account-panel">
    <h1>Account settings</h1>
    <GoogleAccess linking />
  </section>
</template>

<script setup>
import GoogleAccess from '../components/GoogleAccess.vue'
</script>

<style scoped>
.account-panel { max-width: 32rem; margin: 1rem auto; padding: 1.5rem; background: white; border: 1px solid #dbe3ed; border-radius: 16px; }
</style>
