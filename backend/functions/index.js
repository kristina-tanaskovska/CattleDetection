const { onDocumentCreated, onDocumentUpdated } = require('firebase-functions/v2/firestore')
const { onRequest } = require('firebase-functions/v2/https')
const { onCall, HttpsError } = require('firebase-functions/v2/https')
const { defineSecret } = require('firebase-functions/params')
const admin = require('firebase-admin')

admin.initializeApp()
const db = admin.firestore()
const bucket = admin.storage().bucket()
const ingestionSecret = defineSecret('AI_INGESTION_SECRET')

exports.onIncidentCreated = onDocumentCreated('incidents/{incidentId}', async event => {
  const incident = event.data?.data()
  if (!incident || !['CONFIRMED', 'DETECTED'].includes(incident.status)) return
  const ref = event.data.ref
  const claim = await db.runTransaction(async tx => {
    const current = await tx.get(ref)
    if (!current.exists || current.data().notificationSentAt || current.data().notificationClaimedAt) return false
    tx.update(ref, { notificationClaimedAt: admin.firestore.FieldValue.serverTimestamp() })
    return true
  })
  if (!claim) return
  const members = await db.collection('farmMemberships').where('farmId', '==', incident.farmId).get()
  const tokens = []
  for (const member of members.docs) {
    const profile = await db.collection('users').doc(member.data().userId).get()
    const prefs = profile.data()?.notificationPreferences || {}
    if (prefs.enabled === false) continue
    const userTokens = await db.collection('deviceTokens').where('userId', '==', member.data().userId).get()
    tokens.push(...userTokens.docs.map(doc => ({ token: doc.data().token, ref: doc.ref })))
  }
  let sentAt = null
  if (tokens.length) {
    const response = await admin.messaging().sendEachForMulticast({
      tokens: tokens.map(item => item.token),
      notification: { title: 'На кравата ѝ треба внимание', body: 'Една крава се оддалечи од главното стадо. Допрете за да ја видите камерата.' },
      data: { incidentId: event.params.incidentId, farmId: incident.farmId, url: `/?incident=${event.params.incidentId}` },
      webpush: { fcmOptions: { link: `/?incident=${event.params.incidentId}` } },
    })
    sentAt = admin.firestore.FieldValue.serverTimestamp()
    response.responses.forEach((result, index) => {
      if (!result.success && ['messaging/registration-token-not-registered', 'messaging/invalid-registration-token'].includes(result.error?.code)) tokens[index].ref.delete().catch(() => {})
    })
  }
  await ref.update({ notificationSentAt: sentAt, notificationClaimedAt: admin.firestore.FieldValue.delete() })
})

exports.onIncidentResolved = onDocumentUpdated('incidents/{incidentId}', async event => {
  const before = event.data?.before.data()
  const after = event.data?.after.data()
  if (!before || !after || before.status === 'RESOLVED' || after.status !== 'RESOLVED' || after.resolvedNotificationSentAt) return
  const ref = event.data.after.ref
  const claim = await db.runTransaction(async tx => {
    const current = await tx.get(ref)
    if (!current.exists || current.data().resolvedNotificationSentAt) return false
    tx.update(ref, { resolvedNotificationSentAt: admin.firestore.FieldValue.serverTimestamp() })
    return true
  })
  if (!claim) return
  const members = await db.collection('farmMemberships').where('farmId', '==', after.farmId).get()
  const tokens = []
  for (const member of members.docs) {
    const profile = await db.collection('users').doc(member.data().userId).get()
    if (!profile.data()?.notificationPreferences?.resolved) continue
    const docs = await db.collection('deviceTokens').where('userId', '==', member.data().userId).get()
    tokens.push(...docs.docs.map(doc => doc.data().token))
  }
  if (tokens.length) await admin.messaging().sendEachForMulticast({
    tokens,
    notification: { title: 'Кравата се врати кај стадото', body: 'Алармот е разрешен.' },
    data: { incidentId: event.params.incidentId, farmId: after.farmId, url: `/?incident=${event.params.incidentId}` },
    webpush: { fcmOptions: { link: `/?incident=${event.params.incidentId}` } },
  })
})

exports.sendTestNotification = onCall(async request => {
  if (!request.auth) throw new HttpsError('unauthenticated', 'Потребно е да се најавите.')
  const docs = await db.collection('deviceTokens').where('userId', '==', request.auth.uid).get()
  const tokens = docs.docs.map(doc => doc.data().token)
  if (!tokens.length) throw new HttpsError('failed-precondition', 'Нема регистриран уред за известување.')
  await admin.messaging().sendEachForMulticast({ tokens, notification: { title: 'HerdWatch работи', body: 'Тест-известувањето е успешно.' }, data: { url: '/' } })
  return { sent: true }
})

exports.acknowledgeIncident = onCall(async request => {
  if (!request.auth) throw new HttpsError('unauthenticated', 'Потребно е да се најавите.')
  const incidentId = String(request.data?.incidentId || '')
  if (!incidentId) throw new HttpsError('invalid-argument', 'Недостасува алармот.')
  const ref = db.collection('incidents').doc(incidentId)
  const incident = await ref.get()
  if (!incident.exists) throw new HttpsError('not-found', 'Алармот не е пронајден.')
  const membershipId = `${incident.data().farmId}_${request.auth.uid}`
  const membership = await db.collection('farmMemberships').doc(membershipId).get()
  if (!membership.exists) throw new HttpsError('permission-denied', 'Немате пристап до оваа фарма.')
  if (['DETECTED', 'CONFIRMED'].includes(incident.data().status)) {
    await ref.update({ status: 'ACKNOWLEDGED', acknowledgedAt: admin.firestore.FieldValue.serverTimestamp() })
  }
  return { acknowledged: true }
})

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
      let image = null
      let screenshotContentType = 'image/jpeg'
      if (typeof body.screenshotBase64 === 'string') {
        const mime = /^data:(image\/(?:jpeg|png));base64,/i.exec(body.screenshotBase64)?.[1] || body.screenshotMimeType || 'image/jpeg'
        if (!['image/jpeg', 'image/png'].includes(mime)) return res.status(400).json({ error: 'Се прифаќаат само JPEG или PNG слики.' })
        screenshotContentType = mime
        image = Buffer.from(body.screenshotBase64.replace(/^data:image\/(?:jpeg|png);base64,/i, ''), 'base64')
        if (image.length > 5 * 1024 * 1024) return res.status(413).json({ error: 'Сликата е поголема од 5 MB.' })
      }
      const result = await db.runTransaction(async tx => {
        const existing = await tx.get(ref)
        if (existing.exists) return { created: false }
        tx.create(ref, { id: incidentId, farmId, cameraId, trackingId: required(body.trackingId, 'trackingId'), type: body.type || 'SEPARATION', status: 'CONFIRMED', detectedAt: now, confirmedAt: now, acknowledgedAt: null, resolvedAt: null, durationMinutes: Math.max(0, Number(body.durationMinutes) || 0), separatedCowCount: Math.max(1, Math.floor(Number(body.separatedCowCount) || 1)), screenshotPath: null, notificationSentAt: null, description: String(body.description || 'Крава се оддалечи од главното стадо.').slice(0, 500) })
        return { created: true }
      })
      if (image) {
        const existing = await ref.get()
        if (existing.data()?.screenshotPath) return res.json({ ok: true, ...result, screenshotUploaded: true })
        const path = `incidents/${farmId}/${incidentId}/snapshot.${screenshotContentType === 'image/png' ? 'png' : 'jpg'}`
        await bucket.file(path).save(image, { metadata: { contentType: screenshotContentType } })
        await ref.update({ screenshotPath: path })
      }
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
