const { onRequest } = require('firebase-functions/v2/https')
const { defineSecret } = require('firebase-functions/params')
const admin = require('firebase-admin')

admin.initializeApp()
const db = admin.firestore()
const ingestionSecret = defineSecret('AI_INGESTION_SECRET')

function requireSecret(req) {
  const actual = (req.get('authorization') || '').replace(/^Bearer\s+/i, '')
  if (!actual || actual !== ingestionSecret.value()) throw Object.assign(new Error('Неовластено.'), { status: 401 })
}
function required(value, name) {
  if (typeof value !== 'string' || !value.trim()) throw Object.assign(new Error(`Недостасува ${name}.`), { status: 400 })
  return value.trim()
}

exports.aiIngest = onRequest({ secrets: [ingestionSecret], cors: false, maxInstances: 5 }, async (req, res) => {
  if (req.method !== 'POST') return res.status(405).json({ error: 'Користете POST.' })
  try {
    requireSecret(req)
    const body = req.body || {}
    const action = required(body.action, 'action')
    const farmId = required(body.farmId, 'farmId')
    const cameraId = required(body.cameraId, 'cameraId')
    const farm = await db.collection('farms').doc(farmId).get()
    if (!farm.exists) return res.status(404).json({ error: 'Фармата не е пронајдена.' })
    const cameraRef = db.collection('cameras').doc(cameraId)
    const camera = await cameraRef.get()
    if (!camera.exists || camera.data().farmId !== farmId) return res.status(404).json({ error: 'Камерата не е пронајдена на оваа фарма.' })
    const now = admin.firestore.FieldValue.serverTimestamp()
    if (action === 'heartbeat') {
      const detections = Array.isArray(body.detections) ? body.detections.slice(0, 100).flatMap(detection => {
        if (!detection || typeof detection !== 'object') return []
        const box = { x: Number(detection.x), y: Number(detection.y), width: Number(detection.width), height: Number(detection.height) }
        if (![box.x, box.y, box.width, box.height].every(Number.isFinite) || box.x < 0 || box.y < 0 || box.width <= 0 || box.height <= 0 || box.x + box.width > 1 || box.y + box.height > 1) return []
        return [{ trackingId: String(detection.trackingId || '').slice(0, 40), ...box, separated: detection.separated === true }]
      }) : []
      await db.runTransaction(async tx => {
        const status = ({ offline: 'OFFLINE', reconnecting: 'RECONNECTING' })[body.cameraStatus] || 'ONLINE'
        tx.set(cameraRef, { status, lastHeartbeat: now }, { merge: true })
        tx.set(db.collection('herdStatus').doc(farmId), { farmId, cameraId, detectedCowCount: Number(body.detectedCowCount) || 0, separatedCowCount: Number(body.separatedCowCount) || 0, detections, monitoringStatus: status, lastUpdated: now }, { merge: true })
      })
      return res.json({ ok: true })
    }
    if (action === 'incident') {
      const incidentId = required(body.incidentId, 'incidentId')
      const ref = db.collection('incidents').doc(incidentId)
      const result = await db.runTransaction(async tx => {
        const existing = await tx.get(ref)
        if (existing.exists) return { created: false }
        tx.create(ref, { id: incidentId, farmId, cameraId, trackingId: required(body.trackingId, 'trackingId'), type: body.type || 'SEPARATION', status: 'CONFIRMED', detectedAt: now, confirmedAt: now, acknowledgedAt: null, resolvedAt: null, durationMinutes: Math.max(0, Number(body.durationMinutes) || 0), separatedCowCount: Math.max(1, Math.floor(Number(body.separatedCowCount) || 1)), description: String(body.description || 'Крава се оддалечи од главното стадо.').slice(0, 500) })
        return { created: true }
      })
      return res.json({ ok: true, ...result })
    }
    if (action === 'resolve') {
      const incidentId = required(body.incidentId, 'incidentId')
      const ref = db.collection('incidents').doc(incidentId)
      const incident = await ref.get()
      if (!incident.exists || incident.data().farmId !== farmId || incident.data().cameraId !== cameraId) return res.status(404).json({ error: 'Алармот не е пронајден.' })
      await ref.update({ status: 'RESOLVED', resolvedAt: now })
      await db.collection('herdStatus').doc(farmId).set({ separatedCowCount: 0, lastUpdated: now }, { merge: true })
      return res.json({ ok: true })
    }
    return res.status(400).json({ error: 'Непозната акција.' })
  } catch (error) {
    const status = error.status || 500
    console.error('AI ingestion failed:', error.message)
    return res.status(status).json({ error: status === 500 ? 'Внатрешна грешка.' : error.message })
  }
})
