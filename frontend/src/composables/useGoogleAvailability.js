import { ref } from 'vue'
import { request } from '../services/api.js'

export const googleAvailable = ref(false)
let statusRequest

// Login, navigation and the account guard share one check per page load.
export function checkGoogleAvailability() {
  statusRequest ??= request('/auth/google/status/', { signal: AbortSignal.timeout(5000) })
    .then(status => googleAvailable.value = status?.available === true)
    .catch(() => false)
  return statusRequest
}
