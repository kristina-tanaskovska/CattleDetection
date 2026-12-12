import { initializeApp } from 'firebase/app'
import { connectAuthEmulator, getAuth, onAuthStateChanged, signInWithEmailAndPassword, sendPasswordResetEmail, signOut, type User } from 'firebase/auth'
import { collection, connectFirestoreEmulator, deleteDoc, doc, getFirestore, onSnapshot, query, serverTimestamp, setDoc, updateDoc, where } from 'firebase/firestore'
import { deleteToken, getMessaging, getToken, isSupported, onMessage } from 'firebase/messaging'
import type { DetectionBox, Incident } from './types'

const config = {
  apiKey: import.meta.env.VITE_FIREBASE_API_KEY,
  authDomain: import.meta.env.VITE_FIREBASE_AUTH_DOMAIN,
  projectId: import.meta.env.VITE_FIREBASE_PROJECT_ID,
  messagingSenderId: import.meta.env.VITE_FIREBASE_MESSAGING_SENDER_ID,
  appId: import.meta.env.VITE_FIREBASE_APP_ID,
}
const hasAuthConfig = Boolean(config.apiKey && config.authDomain && config.projectId && config.appId)
export const firebaseConfigured = import.meta.env.VITE_USE_FIREBASE === 'true' && hasAuthConfig
const app = firebaseConfigured ? initializeApp(config) : null
export const auth = app ? getAuth(app) : null
export const db = app ? getFirestore(app) : null
let foregroundMessageListenerRegistered = false
if (app && import.meta.env.DEV && import.meta.env.VITE_USE_EMULATORS === 'true') {
  const host = import.meta.env.VITE_EMULATOR_HOST || '127.0.0.1'
  connectAuthEmulator(getAuth(app), `http://${host}:9099`, { disableWarnings: true })
  connectFirestoreEmulator(getFirestore(app), host, 8080)
}

export function onUser(callback: (user: User | null) => void) {
  if (!auth) return () => {}
  return onAuthStateChanged(auth, callback)
}
export function listenPreferences(uid: string, callback: (enabled: boolean, resolved: boolean) => void) {
  if (!db) return () => {}
  return onSnapshot(doc(db, 'users', uid), profile => {
    const prefs = profile.data()?.notificationPreferences || {}
    callback(prefs.enabled !== false, !!prefs.resolved)
  })
}
export async function login(email: string, password: string) {
  if (!auth) throw new Error('Firebase не е поставен.')
  return signInWithEmailAndPassword(auth, email.trim(), password)
}
export function authErrorMessage(error: unknown) {
  const code = typeof error === 'object' && error !== null && 'code' in error ? String((error as { code?: unknown }).code) : ''
  if (code === 'auth/invalid-credential' || code === 'auth/user-not-found' || code === 'auth/wrong-password') return 'Е-поштата или лозинката не се точни.'
  if (code === 'auth/too-many-requests') return 'Имаше премногу обиди. Почекајте малку и обидете се повторно.'
  if (code === 'auth/network-request-failed') return 'Нема врска со серверот. Проверете го интернетот.'
  if (code === 'auth/user-disabled') return 'Оваа сметка е исклучена. Обратете се кај администраторот.'
  if (code === 'auth/invalid-email') return 'Внесете валидна е-пошта.'
  return 'Најавата не успеа. Проверете ги податоците и обидете се повторно.'
}
export async function resetPassword(email: string) {
  if (!auth) throw new Error('Firebase не е поставен.')
  return sendPasswordResetEmail(auth, email.trim())
}
export async function logout() {
  if (auth && app && db && config.messagingSenderId && await isSupported() && import.meta.env.VITE_FIREBASE_VAPID_KEY) {
    try {
      const messaging = getMessaging(app)
      const registration = await navigator.serviceWorker.ready
      const token = await getToken(messaging, { vapidKey: import.meta.env.VITE_FIREBASE_VAPID_KEY, serviceWorkerRegistration: registration })
      if (token) { await deleteDoc(doc(db, 'deviceTokens', token)); await deleteToken(messaging) }
    } catch { /* Sign out even if push token cleanup is unavailable. */ }
  }
  if (auth) await signOut(auth)
}
export async function saveNotificationPreferences(uid: string, enabled: boolean, resolved: boolean) {
  if (!db) return
  await setDoc(doc(db, 'users', uid), { notificationPreferences: { enabled, resolved } }, { merge: true })
}
export async function saveFarmSettings(farmId: string, cameraId: string, values: { farmName: string; expectedHerdSize: number; cameraName: string; streamUrl: string }) {
  if (!db) return
  await setDoc(doc(db, 'farms', farmId), { name: values.farmName, expectedHerdSize: values.expectedHerdSize }, { merge: true })
  await setDoc(doc(db, 'cameras', cameraId), { id: cameraId, farmId, name: values.cameraName, streamUrl: values.streamUrl, sourceType: 'CAMERA' }, { merge: true })
}
export async function acknowledgeRemoteIncident(incidentId: string) {
  if (!db) throw new Error('Firebase не е поставен.')
  await updateDoc(doc(db, 'incidents', incidentId), {
    status: 'ACKNOWLEDGED',
    acknowledgedAt: serverTimestamp(),
  })
}

export function listenFarm(uid: string, callbacks: {
  farm: (farmName: string, farmId: string, role: string, expectedHerdSize: number) => void
  camera: (cameraId: string, cameraName: string, streamUrl: string) => void
  status: (cows: number, separated: number, connected: boolean, timestamp: number, reconnecting: boolean, detections: DetectionBox[]) => void
  incidents: (incidents: Incident[]) => void
  error: (error: Error) => void
}) {
  if (!db) return () => {}
  let stopFarm: (() => void) | undefined
  let stopCameras: (() => void) | undefined
  let stopStatus: (() => void) | undefined
  let stopIncidents: (() => void) | undefined
  let activeFarmId = ''
  let activeRole = ''
  const stopProfile = onSnapshot(doc(db, 'users', uid), profile => {
    const userData = profile.data()
    const farmId = typeof userData?.farmId === 'string' ? userData.farmId : ''
    const role = typeof userData?.role === 'string' ? userData.role : 'FARMER'
    if (!farmId) {
      if (activeFarmId) {
        stopFarm?.(); stopCameras?.(); stopStatus?.(); stopIncidents?.()
        activeFarmId = ''; activeRole = ''
      }
      callbacks.error(new Error('Оваа сметка сè уште нема поврзана снимка.'))
      return
    }
    if (activeFarmId === farmId && activeRole === role) return
    activeFarmId = farmId
    activeRole = role
    stopFarm?.(); stopCameras?.(); stopStatus?.(); stopIncidents?.()
    stopFarm = onSnapshot(doc(db!, 'farms', farmId), farm => {
      if (farm.exists()) callbacks.farm(farm.data().name || '', farmId, role, Number(farm.data().expectedHerdSize) || 0)
      else callbacks.error(new Error('Фармата не е пронајдена.'))
    }, callbacks.error)
    stopCameras = onSnapshot(query(collection(db!, 'cameras'), where('farmId', '==', farmId)), cameras => {
      const camera = cameras.docs[0]
      if (camera) callbacks.camera(camera.id, camera.data().name || 'Камера', camera.data().streamUrl || '')
    }, callbacks.error)
    stopStatus = onSnapshot(doc(db!, 'herdStatus', farmId), status => {
      const data = status.data()
      if (!data) return callbacks.status(0, 0, false, 0, false, [])
      const timestamp = data.lastUpdated?.toMillis?.() || 0
      const fresh = timestamp > 0 && Date.now() - timestamp < 90_000
      callbacks.status(data.detectedCowCount || 0, data.separatedCowCount || 0, data.monitoringStatus === 'ONLINE' && fresh, timestamp, data.monitoringStatus === 'RECONNECTING' && fresh, Array.isArray(data.detections) ? data.detections : [])
    }, callbacks.error)
    stopIncidents = onSnapshot(query(collection(db!, 'incidents'), where('farmId', '==', farmId)), snapshot => {
      const items = snapshot.docs.map(item => {
        const data = item.data()
        return { id: item.id, title: Number(data.separatedCowCount) > 1 ? 'Повеќе крави се одвоија од стадото' : 'Крава се одвои од стадото', farm: 'Вашата фарма', camera: data.cameraName || 'Камера кај пасиштето', trackingId: data.trackingId || '—', status: data.status || 'CONFIRMED', detectedAt: data.detectedAt?.toMillis?.() || Date.now(), durationMinutes: data.durationMinutes || 0, description: data.description || 'Крава се оддалечи од главното стадо.', seen: !!data.acknowledgedAt } as Incident
      })
      callbacks.incidents(items.sort((a, b) => b.detectedAt - a.detectedAt))
    }, callbacks.error)
  }, callbacks.error)
  return () => { stopProfile(); stopFarm?.(); stopCameras?.(); stopStatus?.(); stopIncidents?.() }
}

export async function registerPushToken(uid: string) {
  if (!app || !db || !config.messagingSenderId || !('serviceWorker' in navigator) || !await isSupported() || !import.meta.env.VITE_FIREBASE_VAPID_KEY) throw new Error('Известувањата не се поддржани или не се поставени.')
  const permission = await Notification.requestPermission()
  if (permission !== 'granted') throw new Error('Дозволата не е одобрена.')
  const registration = await navigator.serviceWorker.ready
  const messaging = getMessaging(app)
  const token = await getToken(messaging, { vapidKey: import.meta.env.VITE_FIREBASE_VAPID_KEY, serviceWorkerRegistration: registration })
  if (!token) throw new Error('Не може да се регистрира овој уред.')
  await setDoc(doc(db, 'deviceTokens', token), { userId: uid, token, platform: /android|iphone|ipad/i.test(navigator.userAgent) ? 'mobile' : 'web', createdAt: serverTimestamp(), lastUpdated: serverTimestamp() }, { merge: true })
  if (!foregroundMessageListenerRegistered) {
    onMessage(messaging, message => {
      if (message.notification && document.visibilityState === 'visible') new Notification(message.notification.title || 'Пасиште', { body: message.notification.body, icon: '/icons/icon.svg' })
    })
    foregroundMessageListenerRegistered = true
  }
}
