<script setup>
import { ref, onMounted, watch, onBeforeUnmount, computed, nextTick } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useCaptureReview } from '../composables/useCaptureReview.js'
import { api, request } from '../services/api.js'
import { Play, Square, Wifi, WifiOff } from 'lucide-vue-next'

const route    = useRoute()
const router   = useRouter()

const sessions        = ref([])
const selectedSession = ref('')
const sessionObj      = ref(null)
const captures        = ref([])
const processingCount  = computed(() => captures.value.filter(c => c.status === 'processing').length)
const waitingCount     = computed(() => captures.value.filter(c => c.status === 'queued').length)
const failedCount      = computed(() => captures.value.filter(c => c.status === 'failed').length)
const loadingSessions = ref(false)
const loadingCaptures = ref(false)
const isMounted        = ref(true)
const simulatorEnabled = import.meta.env.VITE_ENABLE_DEVICE_SIMULATOR === 'true'
const simulatorStatus  = ref('')
const simulatorStatusType = ref('info')
const holdProgress     = ref(0)
const holdCompleted    = ref(false)
let holdTimer          = null
let holdInterval       = null
const knownCaptureIds   = ref(new Set())
const loadedSessionId   = ref(null)
const pollingInProgress = ref(false)
const error           = ref('')
const uploadStep       = ref('')

// Unique tab ID for claiming capture commands (persists across page reloads)
const tabId = ref((() => {
  const stored = sessionStorage.getItem('smartboard_tab_id')
  if (stored) return stored
  const id = 'tab-' + crypto.randomUUID()
  sessionStorage.setItem('smartboard_tab_id', id)
  return id
})())

// Device status (ESP32 armed session)
const deviceStatus      = ref({ armed: false })
const deviceStatusError = ref('')
let deviceStatusPoll    = null
const arming            = ref(false)

// ---- FIX 1: these five were used in the code but never created ----
const uploading       = ref(false)
const uploadError     = ref('')
const finalizing      = ref(false)
const isHolding       = ref(false)
let capturePoll       = null
// -------------------------------------------------------------------

// Capture command polling state
let captureCommandPoll = null
const processingCommandId = ref(null)

// Command polling interval (5 seconds)
const CAPTURE_COMMAND_POLL_INTERVAL_MS = 5000

const file            = ref(null)
const preview         = ref('')
const cameraOpen      = ref(false)
const cameraError     = ref('')
const cameraStatus    = ref('')
const cameraInitializing = ref(false)
const videoEl         = ref(null)
const availableCameras = ref([])
const selectedCameraId = ref('')
let cameraStream      = null
const cleaning        = ref({})
const cleanMsg        = ref({})
const cleanError      = ref({})
let captureRevision = 0
let sessionRevision = 0
const workerMode = computed(() => {
  const mode = sessionObj.value?.ocr_upload_trigger_enabled
  return typeof mode === 'boolean' ? mode : null
})
const review = useCaptureReview(api.updateCapture, saved => {
  ++captureRevision
  const i = captures.value.findIndex(c => c.id === saved.id)
  if (i !== -1) captures.value[i] = saved
})
const extractedDrafts = review.drafts
const enlarged        = ref(null)
const ocrSource       = ref({})
const ocrPsm          = ref({})
const ocrCrop         = ref({})
const ocrMinConf      = ref({})
const ocrFilter       = ref({})
const ocrRunning      = ref({})
const ocrMsg          = ref({})
const ocrErr          = ref({})
const ocrConfidence   = ref({})
const ocrMs           = ref({})
const ocrCropped      = ref({})
const ocrWordsDropped = ref({})
const ocrLinesDropped = ref({})
const ocrEngine       = ref({})
const processingCaptureIds = ref(new Set())
const processedCaptureIds = ref(new Set(JSON.parse(localStorage.getItem('smartboard_processed_captures') || '[]')))
const finalizeMsg     = ref('')
const copiedId        = ref(null)

// Session processing status (automatic processing after long press)
const processingStatus    = ref({ status: 'idle' })
let processingPoll      = null
const retryingProcessing  = ref(false)

// LCD status messages (for ESP32 display)
const lcdStatusMessages = {
  idle: 'READY - WAITING FOR BUTTON',
  pending: 'PROCESSING IMAGES',
  cleaning: 'CLEANING IMAGES',
  ocr: 'PERFORMING OCR',
  awaiting_review: 'OCR COMPLETE - AWAITING TEACHER REVIEW',
  pdf: 'GENERATING PDF',
  email: 'SENDING EMAIL',
  completed: 'SESSION COMPLETED',
  failed: 'PROCESSING FAILED'
}

async function loadAllSessions() {
  loadingSessions.value = true
  let all = [], url = '/sessions/'
  while (url) {
    try {
      const data = await request(url)
      if (Array.isArray(data)) { all = all.concat(data); break }
      else if (data.results) { all = all.concat(data.results); url = data.next }
      else break
    } catch { break }
  }
  sessions.value = all.filter(s => s.status !== 'cancelled'); loadingSessions.value = false
}

async function fetchSessionObj(id) {
  const revision = ++sessionRevision
  try {
    const session = await api.session(id)
    if (revision !== sessionRevision || String(id) !== String(selectedSession.value)) return
    sessionObj.value = session
    processingStatus.value = session
  } catch {
    if (revision === sessionRevision) sessionObj.value = null
  }
}

async function fetchDeviceStatus() {
  try {
    const data = await api.cameraStatus()
    deviceStatus.value = data || { armed: false }
    deviceStatusError.value = ''
  } catch {
    deviceStatus.value = { armed: false }
    deviceStatusError.value = 'Cannot reach device status endpoint'
  }
}

function startDeviceStatusPoll() {
  if (deviceStatusPoll) return
  fetchDeviceStatus()
  deviceStatusPoll = setInterval(fetchDeviceStatus, 5000)
}

function stopDeviceStatusPoll() {
  if (deviceStatusPoll) { clearInterval(deviceStatusPoll); deviceStatusPoll = null }
}

async function fetchProcessingStatus(sessionId) {
  await fetchSessionObj(sessionId)
}

function startProcessingStatusPoll(sessionId) {
  if (processingPoll) return
  fetchProcessingStatus(sessionId)
  processingPoll = setInterval(() => fetchProcessingStatus(sessionId), 3000)
}

function stopProcessingStatusPoll() {
  if (processingPoll) { clearInterval(processingPoll); processingPoll = null }
}

// ----------------------------------------------------------------
// Capture command polling (ESP32 button -> Django -> browser camera)
// ----------------------------------------------------------------

async function fetchCaptureCommands() {
  if (!selectedSession.value || workerMode.value === null || uploading.value || processingCommandId.value) return
  try {
    const data = await api.captureCommands('?status=pending&session=' + selectedSession.value)
    const commands = Array.isArray(data) ? data : (data.commands || [])
    for (const cmd of commands) {
      if (!cmd || !cmd.command_id) continue
      // Skip if already processing this command
      if (processingCommandId.value && processingCommandId.value === cmd.command_id) continue
      // Skip if command is already terminal
      if (cmd.status !== 'pending' && cmd.status !== 'processing') continue
      await processCaptureCommand(cmd)
      break // process one command at a time
    }
  } catch {
    // Silently ignore poll errors; next poll will retry
  }
}

function startCaptureCommandPoll() {
  if (captureCommandPoll) return
  fetchCaptureCommands()
  captureCommandPoll = setInterval(fetchCaptureCommands, CAPTURE_COMMAND_POLL_INTERVAL_MS)
}

function stopCaptureCommandPoll() {
  if (captureCommandPoll) { clearInterval(captureCommandPoll); captureCommandPoll = null }
}

async function claimAndProcessCommand(command) {
  const cid = command.command_id
  if (!cid) return
  processingCommandId.value = cid
  try {
    // Claim the command for this tab
    await api.claimCaptureCommand(cid, tabId.value)

    // Open camera and capture
    await openCamera()
    if (!cameraOpen.value) {
      await api.failCaptureCommand(cid, 'Camera not available')
      return
    }

    // Capture frame and upload with command_id + tab_id
    await captureFrame(cid)

    // Mark command complete (upload() already calls completeCaptureCommand on success)
    // But if captureFrame returned without completing, do it here:
    // (upload() handles completion internally after successful capture creation)

  } catch (e) {
    // Don't fail if another tab claimed it first
    if (e && e.status === 409) {
      processingCommandId.value = null
      return
    }
    // Mark command as failed on capture/upload errors
    try { await api.failCaptureCommand(cid, e?.message || 'Capture failed') } catch {}
  } finally {
    processingCommandId.value = null
  }
}

async function processCaptureCommand(command) {
  const cid = command.command_id
  if (!cid) return
  // Prevent concurrent processing of the same command
  if (processingCommandId.value === cid) return
  await claimAndProcessCommand(command)
}

async function retryProcessing() {
  if (!selectedSession.value || retryingProcessing.value) return
  retryingProcessing.value = true
  try {
    await api.retryProcessing(selectedSession.value)
    await fetchProcessingStatus(selectedSession.value)
    await fetchSessionObj(selectedSession.value)
  } catch (e) {
    uploadError.value = e?.message || 'Failed to retry processing'
  } finally {
    retryingProcessing.value = false
  }
}

async function armSelectedSession() {
  if (!selectedSession.value || arming.value) return
  arming.value = true
  try {
    await api.armSession(selectedSession.value)
    await fetchSessionObj(selectedSession.value)
    await fetchDeviceStatus()
  } catch (e) {
    uploadError.value = e?.message || 'Failed to arm session'
  } finally {
    arming.value = false
  }
}

async function disarmSelectedSession() {
  if (!selectedSession.value || arming.value) return
  arming.value = true
  try {
    await api.disarmSession(selectedSession.value)
    await fetchSessionObj(selectedSession.value)
    await fetchDeviceStatus()
  } catch (e) {
    uploadError.value = e?.message || 'Failed to disarm session'
  } finally {
    arming.value = false
  }
}

function markProcessed(id) {
  const next = new Set(processedCaptureIds.value)
  next.add(id)
  processedCaptureIds.value = next
  try { localStorage.setItem('smartboard_processed_captures', JSON.stringify([...next])) } catch {}
}

async function processCapture(c) {
  if (workerMode.value !== false || !c?.id || c.text_reviewed) return
  if (processedCaptureIds.value.has(c.id) || processingCaptureIds.value.has(c.id)) return
  const next = new Set(processingCaptureIds.value)
  next.add(c.id)
  processingCaptureIds.value = next
  try {
    if (isMounted.value) ocrSource.value[c.id] = 'cleaned'
    try { await cleanCapture(c) } catch {}
    const updated = captures.value.find(x => x.id === c.id) || c
    const online = typeof navigator !== 'undefined' ? navigator.onLine : true
    if (online) {
      if (isMounted.value) ocrEngine.value[updated.id] = 'gemini'
      await runOcr(updated)
      if (isMounted.value && ocrErr.value[updated.id]) {
        if (isMounted.value) ocrEngine.value[updated.id] = 'tesseract'
        if (isMounted.value) ocrErr.value[updated.id] = ''
        await runOcr(updated)
      }
    } else {
      if (isMounted.value) ocrEngine.value[updated.id] = 'tesseract'
      await runOcr(updated)
    }
    markProcessed(c.id)
  } catch {}
  finally {
    const done = new Set(processingCaptureIds.value)
    done.delete(c.id)
    processingCaptureIds.value = done
  }
}

// FIX 2: loadingCaptures is now reset in finally (it used to stay true forever,
// which hid the captures list). "silent" is used by the 5-second poll so the
// list does not flicker. Network errors no longer clear the list.
async function fetchCaptures(id, silent = false) {
  const revision = ++captureRevision
  if (isMounted.value && !silent) loadingCaptures.value = true
  try {
    let page = await api.captures('?session=' + id)
    const all = []
    while (true) {
      all.push(...(Array.isArray(page) ? page : page.results))
      if (!page.next) break
      page = await request(page.next)
    }
    if (!isMounted.value || revision !== captureRevision) return false
    if (String(selectedSession.value) !== String(id)) return
    captures.value = all
    captures.value.forEach(c => {
      review.sync(c)
      if (!ocrSource.value[c.id]) ocrSource.value[c.id] = 'threshold'
      if (!ocrPsm.value[c.id]) ocrPsm.value[c.id] = 6
      if (ocrCrop.value[c.id] === undefined) ocrCrop.value[c.id] = true
      if (ocrMinConf.value[c.id] === undefined) ocrMinConf.value[c.id] = 0
      if (ocrFilter.value[c.id] === undefined) ocrFilter.value[c.id] = 'line'
      if (!ocrEngine.value[c.id]) ocrEngine.value[c.id] = 'tesseract'
    })
    const sid = String(id)
    const isFirstLoad = loadedSessionId.value !== sid
    if (isFirstLoad) {
      knownCaptureIds.value = new Set()
      loadedSessionId.value = sid
    }
    for (const c of captures.value) {
      if (!knownCaptureIds.value.has(c.id)) {
        knownCaptureIds.value = new Set([...knownCaptureIds.value, c.id])
        if (workerMode.value === false && !isFirstLoad && !processedCaptureIds.value.has(c.id) && !processingCaptureIds.value.has(c.id)) {
          processCapture(c)
        }
      }
    }
    return true
  } catch {
    return false
  } finally {
    if (isMounted.value && !silent) loadingCaptures.value = false
  }
}

async function listCameras() {
  if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) return
  try {
    const devices = await navigator.mediaDevices.enumerateDevices()
    const cams = devices
      .filter(d => d.kind === 'videoinput')
      .map((d, i) => ({ deviceId: d.deviceId, label: d.label || `Camera ${i + 1}` }))
    availableCameras.value = cams
    // If the previously selected camera disappeared, fall back to default.
    if (selectedCameraId.value && !cams.some(c => c.deviceId === selectedCameraId.value)) {
      selectedCameraId.value = ''
    }
  } catch {
    // Ignore enumeration errors; getUserMedia surfaces the real problem.
  }
}

function describeCameraError(e) {
  const name = e && e.name ? e.name : ''
  switch (name) {
    case 'NotAllowedError':
    case 'SecurityError':
      return 'Camera permission was denied. Allow camera access in your browser and try again.'
    case 'NotFoundError':
    case 'DevicesNotFoundError':
      return 'No camera was found. Connect a USB webcam and try again.'
    case 'NotReadableError':
    case 'TrackStartError':
      return 'The camera could not be started. It may be in use by another application.'
    case 'OverconstrainedError':
    case 'ConstraintNotSatisfiedError':
      return 'The selected camera is not available. Choose a different camera and try again.'
    default:
      return e && e.message ? e.message : 'Camera permission denied or unavailable.'
  }
}

function onCameraEnded() {
  // The underlying device was unplugged or the track ended unexpectedly.
  if (!cameraStream) return
  cameraError.value = 'Camera disconnected. Reconnect the webcam and start the camera again.'
  stopCamera()
}

async function openCamera() {
  cameraError.value = ''
  cameraStatus.value = ''

  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    cameraError.value = 'Camera is not supported in this browser. Use a modern browser on HTTPS or localhost.'
    return
  }

  // Never start a second stream while one is already running or initializing.
  if (cameraStream || cameraInitializing.value) return

  cameraInitializing.value = true
  cameraStatus.value = 'Requesting camera access…'

  const constraints = {
    video: selectedCameraId.value
      ? { deviceId: { exact: selectedCameraId.value } }
      : true,
    audio: false,
  }

  try {
    cameraStream = await navigator.mediaDevices.getUserMedia(constraints)
    cameraOpen.value = true

    // The <video> element is rendered by v-if="cameraOpen", so wait for the
    // DOM to update before grabbing the ref and attaching the stream. Without
    // this the ref is still null and the preview stays blank.
    await nextTick()

    if (videoEl.value) {
      videoEl.value.srcObject = cameraStream
      try { await videoEl.value.play() } catch (e) { /* muted+playsinline usually allows autoplay */ }
    }

    // Detect the device being unplugged mid-session.
    const track = cameraStream.getVideoTracks()[0]
    if (track) track.addEventListener('ended', onCameraEnded)

    cameraInitializing.value = false
    cameraStatus.value = 'Camera connected — live preview active'

    // Labels/ids are only reliable after permission is granted.
    await listCameras()
  } catch (e) {
    cameraInitializing.value = false
    cameraOpen.value = false
    if (cameraStream) {
      cameraStream.getTracks().forEach(t => t.stop())
      cameraStream = null
    }
    cameraStatus.value = ''
    cameraError.value = describeCameraError(e)
  }
}

function stopCamera() {
  if (cameraStream) {
    cameraStream.getTracks().forEach(t => t.stop())
    cameraStream = null
  }
  cameraOpen.value = false
  cameraInitializing.value = false
  cameraStatus.value = ''
  if (videoEl.value) videoEl.value.srcObject = null
}

function cancelCamera() { stopCamera() }

function captureFrame(commandId) {
  return new Promise((resolve, reject) => {
    if (!videoEl.value || !cameraStream) {
      cameraError.value = 'Camera is not ready.'
      reject(new Error('Camera is not ready.'))
      return
    }
    const video = videoEl.value
    const canvas = document.createElement('canvas')
    canvas.width = video.videoWidth || 640
    canvas.height = video.videoHeight || 480
    const ctx = canvas.getContext('2d')
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height)
    canvas.toBlob(async (blob) => {
      if (!blob) {
        cameraError.value = 'Failed to capture frame.'
        reject(new Error('Failed to capture frame.'))
        return
      }
      try {
        const f = new File([blob], 'camera-capture.jpg', { type: 'image/jpeg' })
        file.value = f
        preview.value = URL.createObjectURL(f)
        // Release the webcam as soon as the frame is captured; the upload
        // below does not need the live stream.
        stopCamera()
        // upload() resolves only after the image POST and the backend
        // capture-command completion both finish (or it marks the command
        // failed internally). Awaiting it keeps the processing lock held
        // until the command is truly resolved.
        await upload(commandId)
        resolve()
      } catch (e) {
        reject(e)
      }
    }, 'image/jpeg', 0.92)
  })
}

function retake() {
  file.value = null
  preview.value = ''
  openCamera()
}

const selectedFiles    = ref([])
const fileStatuses     = ref({})

function triggerSimulatorFilePicker() {
  if (holdCompleted.value) { holdCompleted.value = false; return }
  const input = document.getElementById('simulator-file-upload')
  if (input) input.click()
}

function startHold() {
  if (!selectedSession.value || uploading.value || finalizing.value) return
  holdCompleted.value = false
  isHolding.value = true
  holdProgress.value = 0
  const start = Date.now()
  holdInterval = setInterval(() => {
    holdProgress.value = Math.min(100, ((Date.now() - start) / 1500) * 100)
  }, 50)
  holdTimer = setTimeout(async () => {
    clearInterval(holdInterval)
    holdInterval = null
    isHolding.value = false
    holdProgress.value = 0
    holdCompleted.value = true
    await finalizeFromSimulator()
  }, 1500)
}

function cancelHold() {
  if (holdTimer) { clearTimeout(holdTimer); holdTimer = null }
  if (holdInterval) { clearInterval(holdInterval); holdInterval = null }
  isHolding.value = false
  holdProgress.value = 0
}

async function waitForPendingCaptures() {
  const start = Date.now()
  while (processingCaptureIds.value.size > 0) {
    if (Date.now() - start > 30000) {
      simulatorStatus.value = 'Timed out waiting for pending captures.'
      simulatorStatusType.value = 'error'
      return
    }
    await new Promise(resolve => setTimeout(resolve, 250))
  }
}


async function finalizeFromSimulator() {
  if (!selectedSession.value || finalizing.value) return

  finalizing.value = true

  try {
    await waitForPendingCaptures()

    if (processingCaptureIds.value.size > 0) {
      simulatorStatus.value = 'Some captures are still pending. Please try again.'
      simulatorStatusType.value = 'error'
      return
    }

    await api.updateSession(selectedSession.value, {
      status: 'processing'
    })

    await fetchSessionObj(selectedSession.value)

    simulatorStatus.value =
      'Capture ended. Session is ready for OCR review. No PDF has been generated.'
    simulatorStatusType.value = 'success'

  } catch (e) {
    simulatorStatus.value = e?.message || 'Failed to end session.'
    simulatorStatusType.value = 'error'
  } finally {
    finalizing.value = false
  }
}


function onSimulatorFile(e) {
  const f = e.target.files && e.target.files[0]
  if (!f) return
  if (!f.type.startsWith('image/')) { simulatorStatus.value = 'Please select an image file.'; simulatorStatusType.value = 'error'; e.target.value = ''; return }
  if (f.size > 10 * 1024 * 1024) { simulatorStatus.value = 'Image is too large (max 10 MB).'; simulatorStatusType.value = 'error'; e.target.value = ''; return }
  file.value = f
  preview.value = URL.createObjectURL(f)
  simulatorStatus.value = 'Processing capture...'
  simulatorStatusType.value = 'info'
  upload()
  e.target.value = ''
}

function onFile(e) {
  const fs = Array.from(e.target.files || [])
  selectedFiles.value = selectedFiles.value.concat(fs)
  if (fs.length) { file.value = fs[0]; preview.value = URL.createObjectURL(fs[0]) }
  e.target.value = ''
}

async function processAllSelected() {
  if (!selectedFiles.value.length || !selectedSession.value) return
  for (const f of [...selectedFiles.value]) {
    file.value = f
    preview.value = URL.createObjectURL(f)
    fileStatuses.value[f.name] = 'processing'
    uploadError.value = ''
    try {
      await upload()
      // upload() does not throw, it sets uploadError, so check it here
      fileStatuses.value[f.name] = uploadError.value ? 'failed' : 'done'
    } catch (e) {
      fileStatuses.value[f.name] = 'failed'
    }
  }
  file.value = null
  preview.value = ''
  selectedFiles.value = []
}

async function upload(commandId) {
  if (workerMode.value === null) { uploadError.value = 'OCR mode unavailable. Waiting for the backend.'; return }
  if (!file.value) { uploadError.value = 'Please choose an image first.'; return }
  if (!selectedSession.value) { uploadError.value = 'Please select or start a session first.'; return }
  const sessionExists = sessions.value.some(s => String(s.id) === String(selectedSession.value))
  if (!sessionExists) {
    selectedSession.value = ''
    router.replace({ path: route.path, query: { ...route.query, session: undefined } })
    uploadError.value = 'Please select or start a session first.'
    return
  }
  if (uploading.value) return
  uploading.value = true; uploadError.value = ''; uploadStep.value = 'Uploading...'
  try {
    const fd = new FormData(); fd.append('session', selectedSession.value); fd.append('image', file.value)
    if (commandId) fd.append('command_id', commandId)
    if (tabId.value) fd.append('tab_id', tabId.value)
    const created = await api.createCapture(fd)

    // Mark the CaptureCommand as completed after successful image upload.
    // Retry once on a transient failure; if it still fails, mark the command
    // failed so it reaches a terminal state and the ESP32 is not left stuck
    // on CAPTURE SENT (a 'processing' command counts as unresolved forever).
    if (commandId) {
      let completed = false
      for (let attempt = 0; attempt < 2 && !completed; attempt++) {
        try {
          await api.completeCaptureCommand(commandId, created.id, tabId.value)
          completed = true
        } catch (e) {
          if (attempt === 1) {
            throw new Error('Capture saved, but acknowledgment failed.')
          }
        }
      }
    }

    file.value = null; preview.value = ''
    if (workerMode.value === false) await processCapture(created)
    void fetchCaptures(selectedSession.value, true)
  } catch (e) {
    // Mark command as failed if upload itself failed
    if (commandId) {
      try { await api.failCaptureCommand(commandId, e?.message || 'Upload failed') } catch {}
    }
    const detail = e && e.message ? e.message : ''
    uploadError.value = detail || 'Upload failed. Check file type and session.'
    uploadStep.value = ''
  } finally { uploading.value = false; if (uploadStep.value !== 'Done') uploadStep.value = '' }
}

async function saveExtracted(c) {
  try {
    await review.save(c, c.status === 'failed')
    ocrMsg.value[c.id] = 'Text saved successfully.'
    await fetchCaptures(selectedSession.value, true)
  } catch { uploadError.value = 'Failed to save extracted text' }
}

async function generateFinalPdf() {
  if (!selectedSession.value || finalizing.value) return

  if (!confirm('Save all reviewed text and generate the final session PDF?')) return

  finalizing.value = true
  finalizeMsg.value = ''
  uploadError.value = ''

  try {
    const id = selectedSession.value
    await review.preparePdf(async () => {
      if (workerMode.value === null || !await fetchCaptures(id, true)) {
        throw new Error('Unable to load the complete session for PDF generation.')
      }
      return captures.value
    })
    if (id !== selectedSession.value) throw new Error('The selected session changed.')

    // Generate one PDF for the entire session
    await api.generatePdf(id)
    if (id !== selectedSession.value) return

    await fetchSessionObj(id)
    if (id !== selectedSession.value) return
    if (!sessionObj.value || !await fetchCaptures(id, true)) {
      throw new Error('PDF generated, but the session view could not be refreshed.')
    }

    finalizeMsg.value = 'Session finalized and PDF generated successfully.'

  } catch (e) {
    uploadError.value = e?.message || 'Failed to generate final PDF.'
  } finally {
    finalizing.value = false
  }
}

async function copyText(id) {
  try {
    await navigator.clipboard.writeText(extractedDrafts[id] || '')
    copiedId.value = id; setTimeout(() => { copiedId.value = null }, 2000)
  } catch {}
}

async function runOcr(c) {
  if (workerMode.value !== false || c.text_reviewed || review.dirty[c.id]) return
  ocrRunning.value[c.id] = true
  ocrMsg.value[c.id] = ''; ocrErr.value[c.id] = ''; ocrConfidence.value[c.id] = null
  ocrMs.value[c.id] = null; ocrCropped.value[c.id] = null
  ocrWordsDropped.value[c.id] = null; ocrLinesDropped.value[c.id] = null
  try {
    const engine  = ocrEngine.value[c.id] || 'tesseract'
    let src       = ocrSource.value[c.id] || 'threshold'
    if (engine === 'gemini' && src === 'threshold') { src = 'original'; ocrSource.value[c.id] = src }
    const psm     = ocrPsm.value[c.id] || 6
    const crop    = ocrCrop.value[c.id] ? 1 : 0
    const minConf = ocrMinConf.value[c.id] || 0
    const filt    = ocrFilter.value[c.id] || 'line'
    const data = await api.ocrCapture(c.id, `engine=${engine}&source=${src}&psm=${psm}&crop=${crop}&min_conf=${minConf}&filter=${filt}&save=1`)
    ocrCropped.value[c.id]      = data.cropped === true
    ocrWordsDropped.value[c.id] = data.words_dropped || 0
    ocrLinesDropped.value[c.id] = data.lines_dropped || 0
    if (!data.text || !String(data.text).trim()) {
      ocrMsg.value[c.id] = 'No text was detected.'
    } else {
      await fetchCaptures(selectedSession.value, true)
      ocrMsg.value[c.id]           = 'OCR draft ready — review before saving.'
      ocrConfidence.value[c.id]    = data.confidence
      ocrMs.value[c.id]            = data.ms
    }
  } catch (e) { ocrErr.value[c.id] = e.message || 'Cannot reach the backend' }
  finally { ocrRunning.value[c.id] = false }
}

async function cleanCapture(c) {
  if (workerMode.value !== false || cleaning.value[c.id]) return
  cleaning.value[c.id] = true; cleanMsg.value[c.id] = ''; cleanError.value[c.id] = ''
  try {
    const data = await api.cleanCapture(c.id)
    if (data.clean_ms != null) cleanMsg.value[data.id] = `Cleaned in ${data.clean_ms} ms`
  } catch (e) { cleanError.value[c.id] = e.message || 'Cleaning failed' }
  finally { cleaning.value[c.id] = false }
}

async function deleteCapture(c) {
  if (!confirm('Delete this capture?')) return
  try {
    await api.deleteCapture(c.id)
    await fetchCaptures(selectedSession.value, true)
  } catch { uploadError.value = 'Failed to delete capture' }
}


async function endSession() {
  if (!selectedSession.value) return
  if (!confirm('End this capture session and begin automatic processing?')) return

  finalizing.value = true
  finalizeMsg.value = ''
  uploadError.value = ''

  try {
    // Use the device end-session endpoint which triggers automatic processing
    await api.deviceEndSession()

    await fetchSessionObj(selectedSession.value)
    await fetchDeviceStatus()

    finalizeMsg.value = 'Session ended. Review the saved captures before generating the PDF.'
  } catch (e) {
    uploadError.value = e.message || 'Failed to end session'
  } finally {
    finalizing.value = false
  }
}


// FIX 3: the 5-second timer used to only set a flag and never refresh anything.
// Now it really reloads the captures so the status badges update.
watch(selectedSession, async (v) => {
  cancelHold()
  simulatorStatus.value = ''
  const current = route.query.session
  if (String(current || '') !== String(v || '')) {
    router.replace({ path: route.path, query: { ...route.query, session: v || undefined } })
  }
  if (capturePoll) { clearInterval(capturePoll); capturePoll = null }
  stopProcessingStatusPoll()
  stopCaptureCommandPoll()
  sessionObj.value = null
  ++sessionRevision
  ++captureRevision
  captures.value = []
  if (v) {
    await fetchSessionObj(v)
    if (v !== selectedSession.value) return
    await fetchCaptures(v)
    if (v !== selectedSession.value) return
    await fetchDeviceStatus()
    startDeviceStatusPoll()
    startProcessingStatusPoll(v)
    startCaptureCommandPoll()
    if (isMounted.value) finalizeMsg.value = ''
    if (!isMounted.value) return
    capturePoll = setInterval(async () => {
      if (pollingInProgress.value || uploading.value || finalizing.value) return
      pollingInProgress.value = true
      try { await fetchCaptures(v, true) }
      finally { pollingInProgress.value = false }
    }, 5000)
  }
  else { if (isMounted.value) { sessionObj.value = null; captures.value = []; stopDeviceStatusPoll(); stopProcessingStatusPoll(); stopCaptureCommandPoll() } }
})

onBeforeUnmount(() => {
  isMounted.value = false
  try { cancelHold() } catch (err) { console.error('[SmartBoard] unmount cleanup', err) }
  try { stopCamera() } catch (err) { console.error('[SmartBoard] unmount cleanup', err) }
  try { if (capturePoll) clearInterval(capturePoll) } catch (err) { console.error('[SmartBoard] unmount cleanup', err) }
  try { stopDeviceStatusPoll() } catch (err) { console.error('[SmartBoard] unmount cleanup', err) }
  try { stopProcessingStatusPoll() } catch (err) { console.error('[SmartBoard] unmount cleanup', err) }
  try { stopCaptureCommandPoll() } catch (err) { console.error('[SmartBoard] unmount cleanup', err) }
})
onMounted(async () => {
  await loadAllSessions()
  listCameras()
  const q = route.query.session
  if (q) {
    const exists = sessions.value.some(s => String(s.id) === String(q))
    if (exists) selectedSession.value = String(q)
    else router.replace({ path: route.path, query: { ...route.query, session: undefined } })
  }
})
</script>

<template>
  <div>
    <div class="page-header">
      <h1>Whiteboard Capture</h1>
      <p>Upload board images, clean them, run OCR, and finalize your session.</p>
    </div>

    <!-- No sessions yet -->
    <div v-if="sessions.length === 0 && !loadingSessions" class="alert alert-warn">
      No lesson sessions found. <router-link to="/sessions">Create a session</router-link> first.
    </div>

    <!-- Session selector -->
    <div class="card mb-4">
      <label style="display:block; font-size:.8125rem; font-weight:500; color:var(--muted); margin-bottom:.5rem;">Active Session</label>
      <div style="display:flex; align-items:center; gap:.75rem; flex-wrap:wrap;">
        <select :disabled="finalizing || uploading || !!processingCommandId" v-model="selectedSession" style="flex:1; min-width:200px; max-width:480px;">
          <option value="">Select a session…</option>
          <option v-for="s in sessions" :key="s.id" :value="s.id">{{ s.course_code }} – {{ s.title }} ({{ s.date }})</option>
        </select>
        <div v-if="sessionObj" style="display:flex; align-items:center; gap:.5rem;">
          <span :class="'badge badge-' + sessionObj.status">{{ sessionObj.status }}</span>
        </div>
        <button
          v-if="selectedSession && sessionObj && (sessionObj.status === 'draft' || sessionObj.status === 'processing') && !deviceStatus.armed"
          class="btn btn-primary btn-sm"
          @click="armSelectedSession"
          :disabled="arming"
          title="Arm this session for ESP32 capture"
        >
          <Play style="width:14px;height:14px;" />
          <span v-if="arming" class="spinner" style="width:12px;height:12px;border-width:2px;"></span>
          Start Capture
        </button>
        <button
          v-else-if="selectedSession && sessionObj && sessionObj.status === 'capturing' && deviceStatus.armed"
          class="btn btn-warning btn-sm"
          @click="disarmSelectedSession"
          :disabled="arming"
          title="Disarm this session (stop ESP32 capture)"
        >
          <Square style="width:14px;height:14px;" />
          <span v-if="arming" class="spinner" style="width:12px;height:12px;border-width:2px;"></span>
          Stop Capture
        </button>
      </div>
      <div style="display:flex; align-items:center; gap:.625rem; margin-top:.75rem;">
        <span
          :style="{
            width: '8px',
            height: '8px',
            borderRadius: '50%',
            flexShrink: 0,
            background: deviceStatus.armed ? '#22c55e' : '#475569'
          }"
        ></span>
        <span style="font-size:.8125rem; color:var(--muted);">
          {{ deviceStatus.armed
              ? 'ESP32 armed – session ' + (deviceStatus.session_id || selectedSession) + ' ready for capture'
              : 'ESP32 not armed – click Start Capture to arm the session'
          }}
        </span>
      </div>
      <div v-if="deviceStatusError" class="alert alert-error" style="margin-top:.5rem; font-size:.8125rem;">{{ deviceStatusError }}</div>
    </div>

    <!-- Upload + Finalize -->
    <p v-if="selectedSession && workerMode === null" class="alert alert-error">OCR mode unavailable. Capture processing is paused until the backend responds.</p>
    <div v-if="selectedSession" class="card mb-4">
      <div style="display:flex; align-items:center; gap:.5rem; flex-wrap:wrap; margin-bottom:.75rem;">
        <button v-if="!cameraOpen && !cameraInitializing" class="btn btn-secondary btn-sm" @click="openCamera" :disabled="uploading">Start Camera</button>
        <button v-if="cameraInitializing" class="btn btn-secondary btn-sm" disabled>
          <span class="spinner" style="width:12px;height:12px;border-width:2px;"></span>Starting…
        </button>
        <button v-if="cameraOpen" class="btn btn-primary btn-sm" :disabled="workerMode === null" @click="captureFrame()">Capture Whiteboard</button>
        <button v-if="cameraOpen" class="btn btn-secondary btn-sm" @click="cancelCamera">Stop Camera</button>
        <button v-if="file && preview && !cameraOpen && !cameraInitializing" class="btn btn-secondary btn-sm" @click="retake">Retake</button>
        <select
          v-if="availableCameras.length > 1 && !cameraOpen && !cameraInitializing"
          v-model="selectedCameraId"
          style="width:auto; min-width:180px; max-width:280px;"
          title="Select camera"
        >
          <option value="">Default camera</option>
          <option v-for="(cam, i) in availableCameras" :key="cam.deviceId || ('cam-' + i)" :value="cam.deviceId">{{ cam.label }}</option>
        </select>
      </div>
      <div v-if="cameraStatus" class="alert alert-info" style="margin-bottom:.75rem;">{{ cameraStatus }}</div>
      <div v-if="cameraError" class="alert alert-error" style="margin-bottom:.75rem;">{{ cameraError }}</div>
      <div v-if="cameraOpen" style="margin-bottom:.75rem; text-align:center;">
        <video ref="videoEl" autoplay playsinline muted style="max-width:100%; max-height:60vh; border-radius:.5rem; border:1px solid var(--border); background:#000;"></video>
      </div>
      <div style="display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:.75rem; margin-bottom:1rem;">
        <h2 style="font-size:.9375rem; margin:0;">Upload Image</h2>
        <button
          class="btn btn-primary btn-sm"
          @click="endSession"
          :disabled="finalizing || !sessionObj || sessionObj.status !== 'capturing'"
        >
          <span v-if="finalizing" class="spinner" style="width:13px;height:13px;border-width:2px;"></span>
          {{ finalizing ? 'Ending Session…' : 'End Session' }}
        </button>
      </div>

      <!-- Drop zone style upload -->
      <div style="border:2px dashed var(--border); border-radius:.5rem; padding:1.25rem; text-align:center; margin-bottom:.875rem; transition:border-color .15s;">
        <input type="file" id="file-upload" accept="image/jpeg,image/png,image/webp" multiple @change="onFile" style="display:none;" />
        <label for="file-upload" style="cursor:pointer; display:flex; flex-direction:column; align-items:center; gap:.5rem;">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" style="width:32px;height:32px;color:var(--muted);"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
          <span style="font-size:.875rem; color:var(--muted);">{{ file ? file.name : 'Click to select an image (JPG, PNG, WEBP)' }}</span>
        </label>
      </div>

      <div v-if="preview" style="margin-bottom:.875rem; text-align:center;">
        <img :src="preview" style="max-height:220px; max-width:100%; border-radius:.5rem; border:1px solid var(--border);" />
      </div>

      <div style="display:flex; align-items:center; gap:.5rem; flex-wrap:wrap;">
        <button class="btn btn-primary" @click="upload()" :disabled="!file || uploading || workerMode === null">
          <span v-if="uploading" class="spinner" style="width:14px;height:14px;border-width:2px;"></span>
          {{ uploading ? 'Uploading…' : 'Upload' }}
        </button>
        <span v-if="!selectedSession" style="font-size:.8125rem; color:var(--muted);">Start a session first</span>
        <span v-else-if="!file" style="font-size:.8125rem; color:var(--muted);">Choose an image first</span>
        <button v-if="file" class="btn btn-secondary btn-sm" @click="file=null; preview=''">Clear</button>
      </div>

      <div v-if="uploadStep" class="alert alert-info" style="margin-top:.75rem; margin-bottom:0;">
        <span class="spinner" style="width:12px;height:12px;border-width:2px; margin-right:.5rem;"></span>{{ uploadStep }}
      </div>
      <div v-if="uploadError" class="alert alert-error" style="margin-top:.75rem; margin-bottom:0;">{{ uploadError }}</div>
      <div v-if="finalizeMsg" class="alert alert-success" style="margin-top:.75rem; margin-bottom:0;" v-html="finalizeMsg"></div>
    </div>

    <!-- Selected files -->
    <div v-if="selectedFiles.length" class="card mb-4">
      <div style="display:flex; align-items:center; justify-content:space-between; margin-bottom:.5rem;">
        <h2 style="font-size:.9375rem; margin:0;">Selected images</h2>
        <button class="btn btn-primary btn-sm" @click="processAllSelected" :disabled="uploading">Process all</button>
      </div>
      <ul style="list-style:none; padding:0; margin:0; display:flex; flex-direction:column; gap:.375rem;">
        <li v-for="f in selectedFiles" :key="f.name" style="display:flex; align-items:center; justify-content:space-between; gap:.5rem;">
          <span style="font-size:.8125rem; color:var(--text);">{{ f.name }}</span>
          <span style="font-size:.75rem; color:var(--muted);">{{ fileStatuses[f.name] || 'pending' }}</span>
          <button class="btn btn-ghost btn-sm" @click="selectedFiles = selectedFiles.filter(x => x !== f)" :disabled="uploading">Remove</button>
        </li>
      </ul>
    </div>

    <!-- Device Simulator -->
    <div v-if="simulatorEnabled" class="card mb-4">
      <div class="section-title">Device Button Simulator</div>
      <p style="font-size:.8125rem; color:var(--muted); margin-bottom:.75rem;">Tap = capture one image. Hold ~1.5s = end session and generate PDF.</p>
      <input type="file" id="simulator-file-upload" accept="image/*" style="display:none;" @change="onSimulatorFile" />
      <div style="display:flex; align-items:center; gap:.75rem; flex-wrap:wrap;">
        <button
          class="btn btn-primary"
          :disabled="uploading || finalizing || !selectedSession"
          @pointerdown.prevent="startHold"
          @pointerup.prevent="cancelHold"
          @pointerleave="cancelHold"
          @pointercancel="cancelHold"
          @contextmenu.prevent
          @click.prevent="triggerSimulatorFilePicker"
        >
          {{ isHolding ? 'Hold to finalize...' : 'Simulator button' }}
        </button>
        <button
  class="btn btn-secondary btn-sm"
  @click="finalizeFromSimulator"
  :disabled="finalizing || uploading || !selectedSession"
>
  {{ finalizing ? 'Ending session...' : 'End Session' }}
</button>
      </div>
      <div v-if="isHolding" style="margin-top:.75rem;">
        <div style="height:6px; background:var(--border); border-radius:3px; overflow:hidden;">
          <div :style="'width:' + holdProgress + '%; height:100%; background:var(--accent); transition:width .05s linear;'" ></div>
        </div>
      </div>
      <div v-if="simulatorStatus" :class="simulatorStatusType === 'error' ? 'alert alert-error' : simulatorStatusType === 'success' ? 'alert alert-success' : simulatorStatusType === 'warn' ? 'alert alert-warn' : 'alert alert-info'" style="margin-top:.75rem; margin-bottom:0;">{{ simulatorStatus }}</div>
      <div v-if="!selectedSession" class="alert alert-warn" style="margin-top:.75rem; margin-bottom:0;">Start a session first.</div>
    </div>

    <div v-if="selectedSession && (processingCount || waitingCount || failedCount)" style="font-size:.8125rem; color:var(--muted); margin-bottom:.75rem;">
      {{ processingCount }} processing, {{ waitingCount }} waiting, {{ failedCount }} failed
    </div>

    <!-- Captures grid -->
    <div v-if="selectedSession">
      <div style="display:flex; align-items:center; justify-content:space-between; margin-bottom:.875rem;">
        <h2 style="font-size:.9375rem; margin:0;">
          Captures
          <span style="font-size:.8rem; font-weight:400; color:var(--muted); margin-left:.5rem;">{{ captures.length }}</span>
        </h2>
      </div>

      <div v-if="loadingCaptures" class="flex items-center gap-2" style="color:var(--muted); font-size:.875rem; margin-bottom:1rem;">
        <span class="spinner"></span> Loading captures…
      </div>
      <div v-else-if="captures.length === 0" class="card">
        <div class="empty-state" style="padding:1.5rem 1rem;">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"/><circle cx="12" cy="13" r="4"/></svg>
          <span>No captures yet. Upload an image above to get started.</span>
        </div>
      </div>

      <div v-else style="display:flex; flex-direction:column; gap:1.25rem;">
        <div v-for="c in captures" :key="c.id" class="card" style="margin-bottom:0;">

          <!-- Status badge -->
          <div v-if="c.status" style="margin-bottom:.625rem;">
            <span v-if="c.status === 'queued'" class="badge" style="background:var(--surface-2); color:var(--muted);">Waiting</span>
            <span v-else-if="c.status === 'processing'" class="badge badge-processing" style="display:inline-flex; align-items:center; gap:.375rem;">
              <span class="spinner" style="width:10px; height:10px; border-width:2px;"></span> Processing…
            </span>
            <span v-else-if="c.status === 'done'" class="badge badge-finalized">{{ c.text_reviewed ? 'Reviewed' : 'Done' }}</span>
            <span v-else-if="c.status === 'failed'" class="badge badge-capturing">Failed</span>
            <div v-if="c.status === 'failed' && c.error_message" style="font-size:.75rem; color:var(--danger); margin-top:.375rem;">{{ c.error_message }}</div>
          </div>

          <!-- Images row -->
          <div :style="c.cleaned_image ? 'display:grid; grid-template-columns:1fr 1fr; gap:.75rem; margin-bottom:1rem;' : 'margin-bottom:1rem;'">
            <div>
              <div style="font-size:.7rem; font-weight:600; letter-spacing:.06em; text-transform:uppercase; color:var(--muted); margin-bottom:.375rem;">Original</div>
              <img :src="c.image" loading="lazy" decoding="async" @click="enlarged = c.image" />
            </div>
            <div v-if="c.cleaned_image">
              <div style="font-size:.7rem; font-weight:600; letter-spacing:.06em; text-transform:uppercase; color:var(--muted); margin-bottom:.375rem;">Cleaned</div>
              <img :src="c.cleaned_image" loading="lazy" decoding="async" @click="enlarged = c.cleaned_image" />
            </div>
          </div>

          <!-- Clean action feedback -->
          <div v-if="cleanMsg[c.id]" class="alert alert-success" style="margin-bottom:.75rem;">{{ cleanMsg[c.id] }}</div>
          <div v-if="cleanError[c.id]" class="alert alert-error" style="margin-bottom:.75rem;">{{ cleanError[c.id] }}</div>

          <!-- ── OCR Panel ── -->
          <div style="border-top:1px solid var(--border); padding-top:.875rem;">
            <div class="section-title" style="margin-bottom:.75rem;">Text Recognition (OCR)</div>

            <template v-if="workerMode === false">
            <!-- Engine + source + psm row -->
            <div style="display:flex; flex-wrap:wrap; align-items:center; gap:.5rem; margin-bottom:.625rem;">
              <select v-model="ocrEngine[c.id]" style="width:auto; min-width:120px;">
                <option value="tesseract">Tesseract</option>
                <option value="gemini">Gemini AI</option>
              </select>
              <select v-model="ocrSource[c.id]" style="width:auto; min-width:130px;">
                <option value="original">Original image</option>
                <option value="cleaned">Cleaned image</option>
                <option value="threshold" :disabled="ocrEngine[c.id] === 'gemini'">OCR-optimized</option>
              </select>
              <select v-model="ocrPsm[c.id]" :disabled="ocrEngine[c.id] === 'gemini'" :style="'width:auto; min-width:150px; opacity:' + (ocrEngine[c.id] === 'gemini' ? 0.45 : 1) + ';'">
                <option :value="6">Single block (PSM 6)</option>
                <option :value="11">Sparse text (PSM 11)</option>
                <option :value="3">Auto (PSM 3)</option>
              </select>
              <button class="btn btn-primary btn-sm" @click="runOcr(c)" :disabled="ocrRunning[c.id]">
                <span v-if="ocrRunning[c.id]" class="spinner" style="width:12px;height:12px;border-width:2px;"></span>
                {{ ocrRunning[c.id] ? 'Running OCR…' : 'Run OCR' }}
              </button>
            </div>

            <!-- Advanced options (Tesseract only) -->
            <div v-if="ocrEngine[c.id] !== 'gemini'" style="display:flex; flex-wrap:wrap; gap:.75rem 1.25rem; margin-bottom:.625rem;">
              <label style="display:flex; align-items:center; gap:.375rem; font-size:.8125rem; color:var(--muted); cursor:pointer;">
                <input type="checkbox" v-model="ocrCrop[c.id]" style="width:14px;height:14px; accent-color:var(--accent); cursor:pointer;" />
                Crop to board first
              </label>
              <label style="display:flex; align-items:center; gap:.375rem; font-size:.8125rem; color:var(--muted);">
                Noise filter:
                <select v-model.number="ocrMinConf[c.id]" style="width:auto; min-width:110px; padding:.25rem .5rem;">
                  <option :value="0">Off</option>
                  <option :value="30">Light (30)</option>
                  <option :value="40">Medium (40)</option>
                </select>
              </label>
              <label style="display:flex; align-items:center; gap:.375rem; font-size:.8125rem; color:var(--muted);">
                Filter type:
                <select v-model="ocrFilter[c.id]" style="width:auto; min-width:110px; padding:.25rem .5rem;">
                  <option value="line">Whole lines</option>
                  <option value="word">Single words</option>
                </select>
              </label>
            </div>

            </template>
            <!-- OCR result feedback -->
            <div v-if="ocrErr[c.id]" class="alert alert-error" style="margin-bottom:.5rem;">{{ ocrErr[c.id] }}</div>
            <div v-if="ocrMsg[c.id]" class="alert alert-success" style="margin-bottom:.5rem;">{{ ocrMsg[c.id] }}</div>

            <div v-if="workerMode === false && ocrEngine[c.id] !== 'gemini'" style="display:flex; flex-wrap:wrap; gap:.5rem 1rem; margin-bottom:.5rem;">
              <span v-if="ocrCropped[c.id] === true"  style="font-size:.75rem; color:var(--muted);">✓ Cropped to board</span>
              <span v-if="ocrCropped[c.id] === false" style="font-size:.75rem; color:var(--warning);">Board not found — full image used</span>
              <span v-if="ocrWordsDropped[c.id] > 0" style="font-size:.75rem; color:var(--muted);">{{ ocrWordsDropped[c.id] }} words filtered</span>
              <span v-if="ocrLinesDropped[c.id] > 0" style="font-size:.75rem; color:var(--muted);">{{ ocrLinesDropped[c.id] }} lines filtered</span>
              <span v-if="typeof ocrConfidence[c.id] === 'number'" style="font-size:.75rem; color:var(--muted);">Confidence: {{ Math.round(ocrConfidence[c.id]) }}%</span>
              <span v-if="typeof ocrMs[c.id] === 'number'" style="font-size:.75rem; color:var(--muted);">Time: {{ ocrMs[c.id] }} ms</span>
            </div>

            <!-- Extracted text textarea -->
            <div style="position:relative; margin-bottom:.625rem;">
              <label style="font-size:.75rem; font-weight:500; color:var(--muted); margin-bottom:.375rem; display:block;">Extracted text <span style="font-weight:400;">(review and edit before saving)</span></label>
              <textarea
                :value="extractedDrafts[c.id]" @input="review.edit(c, $event.target.value)" :disabled="finalizing"
                rows="5"
                placeholder="Review the recognized text or enter a correction."
                style="font-family:monospace; font-size:.8125rem; line-height:1.7; resize:vertical;"
              ></textarea>
            </div>

            <!-- Action buttons -->
            <div style="display:flex; align-items:center; gap:.5rem; flex-wrap:wrap;">
              <button class="btn btn-primary btn-sm" :disabled="finalizing || (!review.dirty[c.id] && c.status !== 'failed')" @click="saveExtracted(c)">{{ c.status === 'failed' ? 'Accept reviewed text and resolve failure' : 'Save text' }}</button>
              <button class="btn btn-secondary btn-sm" @click="copyText(c.id)" :disabled="!extractedDrafts[c.id]">
                {{ copiedId === c.id ? '✓ Copied' : 'Copy text' }}
              </button>
              <button class="btn btn-secondary btn-sm" v-if="workerMode === false" @click="cleanCapture(c)" :disabled="cleaning[c.id]">
                <span v-if="cleaning[c.id]" class="spinner" style="width:12px;height:12px;border-width:2px;"></span>
                {{ cleaning[c.id] ? 'Cleaning…' : c.cleaned_image ? 'Clean again' : 'Clean image' }}
              </button>
              <button class="btn btn-ghost btn-sm" @click="deleteCapture(c)" style="color:var(--danger); margin-left:auto;">Delete</button>
            </div>
          </div>
        </div>
            </div>

      <!-- Session Processing Status -->
      <div v-if="sessionObj && (sessionObj.status === 'processing' || sessionObj.processing_status)" class="card mb-4">
        <div class="section-title" style="margin-bottom:.75rem; display:flex; align-items:center; justify-content:space-between;">
          Automatic Processing Status
          <span v-if="processingStatus.status && processingStatus.status !== 'idle'" class="badge badge-processing" style="font-size:.75rem;">
            {{ lcdStatusMessages[processingStatus.processing_status] || processingStatus.processing_status }}
          </span>
        </div>
        
        <div v-if="processingStatus.processing_status" style="display:flex; flex-direction:column; gap:.5rem;">
          <div style="display:flex; align-items:center; gap:.75rem; flex-wrap:wrap;">
            <div style="display:flex; align-items:center; gap:.5rem;">
              <span :class="'status-indicator status-' + processingStatus.processing_status" style="width:10px; height:10px; border-radius:50%; background:var(--accent);"></span>
              <span style="font-weight:500; text-transform:capitalize;">{{ processingStatus.processing_status }}</span>
            </div>
            <span v-if="processingStatus.processing_error" style="font-size:.75rem; color:var(--danger);">Error: {{ processingStatus.processing_error }}</span>
          </div>
          
          <div v-if="processingStatus.processing_status === 'failed'" class="alert alert-error" style="margin-top:.5rem;">
            <div><strong>Processing Failed</strong></div>
            <div style="font-size:.8125rem; margin-top:.25rem;">{{ processingStatus.processing_error || 'Unknown error' }}</div>
            <div style="margin-top:.5rem;">
              <button class="btn btn-primary btn-sm" v-if="workerMode === false" @click="retryProcessing" :disabled="retryingProcessing">
                <span v-if="retryingProcessing" class="spinner" style="width:12px;height:12px;border-width:2px;"></span>
                {{ retryingProcessing ? 'Retrying…' : 'Retry Processing' }}
              </button>
            </div>
          </div>
          
          <div v-else-if="processingStatus.processing_status === 'awaiting_review'" class="alert alert-info" style="margin-top:.5rem;">
            <div><strong>Ready for teacher review</strong></div>
            <div style="font-size:.8125rem; margin-top:.25rem;">Review the capture text and resolve any OCR failures before generating the PDF.</div>
          </div>

          <div v-else-if="processingStatus.processing_status === 'completed'" class="alert alert-success" style="margin-top:.5rem;">
            <div><strong>Processing Completed Successfully</strong></div>
            <div style="font-size:.8125rem; margin-top:.25rem;">
              PDF Generated: {{ processingStatus.pdf_generated ? 'Yes' : 'No' }} | 
              Email Sent: {{ processingStatus.email_sent ? 'Yes' : 'No' }} | 
              Retries: {{ processingStatus.retry_count || 0 }}
            </div>
          </div>
          
          <div v-else-if="processingStatus.processing_status !== 'idle'" class="alert alert-info" style="margin-top:.5rem;">
            <div style="display:flex; align-items:center; gap:.5rem;">
              <span class="spinner" style="width:14px;height:14px;border-width:2px;"></span>
              <span>Automatic processing in progress: {{ lcdStatusMessages[processingStatus.processing_status] || processingStatus.processing_status }}</span>
            </div>
          </div>
        </div>
      </div>

      <!-- Generate final session PDF -->
      <div
        v-if="captures.length > 0 && sessionObj && sessionObj.status === 'processing'"
        style="display:flex; justify-content:flex-end; margin-top:1rem;"
      >
        <button
          class="btn btn-primary"
          @click="generateFinalPdf"
          :disabled="workerMode === null || finalizing || processingCount > 0 || waitingCount > 0"
        >
          <span v-if="finalizing" class="spinner" style="width:14px;height:14px;border-width:2px;"></span>
          {{ finalizing ? 'Generating PDF…' : 'Generate Final PDF' }}
        </button>
      </div>
    </div>

    <!-- Lightbox -->
    <div v-if="enlarged" class="overlay" @click="enlarged = null">
      <img :src="enlarged" style="max-width:95vw; max-height:90vh; border-radius:.5rem; box-shadow:0 20px 60px rgba(0,0,0,.6);" />
    </div>
  </div>
</template>
