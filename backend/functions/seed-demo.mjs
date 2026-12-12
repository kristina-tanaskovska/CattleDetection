import admin from 'firebase-admin'

if (!process.env.FIRESTORE_EMULATOR_HOST && process.env.ALLOW_PRODUCTION_SEED !== 'true') {
  throw new Error('Скрипт работи само со Firebase Emulator. За намерно пополнување на проект, поставете ALLOW_PRODUCTION_SEED=true.')
}
if (!admin.apps.length) admin.initializeApp({ projectId: process.env.GCLOUD_PROJECT || 'herdwatch-demo' })
const db = admin.firestore()
const now = admin.firestore.Timestamp.now()
const farmId = 'demo-green-hill'
const userId = process.env.DEMO_USER_ID || 'demo-farmer'
const batch = db.batch()
batch.set(db.doc(`users/${userId}`), { id: userId, displayName: 'Демо-земјоделец', email: 'farmer@example.test', role: 'FARMER', preferredLanguage: 'mk', notificationPreferences: { enabled: true, resolved: false }, createdAt: now })
batch.set(db.doc(`farms/${farmId}`), { id: farmId, name: 'Демо фарма Зелен Рид', ownerId: userId, location: 'Северно пасиште', expectedHerdSize: 24, createdAt: now, isDemo: true })
batch.set(db.doc(`farmMemberships/${farmId}_${userId}`), { farmId, userId, role: 'FARMER', createdAt: now })
batch.set(db.doc('cameras/demo-camera-01'), { id: 'demo-camera-01', farmId, name: 'Камера кај пасиштето', streamUrl: '', annotatedStreamUrl: '', status: 'ONLINE', lastHeartbeat: now, sourceType: 'SIMULATION' })
batch.set(db.doc(`herdStatus/${farmId}`), { farmId, cameraId: 'demo-camera-01', detectedCowCount: 24, separatedCowCount: 0, monitoringStatus: 'ONLINE', lastUpdated: now })
await batch.commit()
console.log(`Демо-фарма ${farmId} е подготвена. Поврзете ја со тест-корисник ${userId} во Auth Emulator.`)
