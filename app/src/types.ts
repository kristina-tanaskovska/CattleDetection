export type Page = 'home' | 'live' | 'alerts' | 'settings'
export type AlertStatus = 'DETECTED' | 'CONFIRMED' | 'ACKNOWLEDGED' | 'RESOLVED'
export type MonitoringStatus = 'normal' | 'attention' | 'multiple' | 'offline' | 'waiting'
export type MonitoringState = 'ONLINE' | 'OFFLINE' | 'RECONNECTING'
export type UserRole = 'FARMER' | 'ADMINISTRATOR'
export type SourceType = 'VIDEO' | 'SIMULATION' | 'CAMERA' | 'DRONE'
export type FirestoreTime = number | string | Date | { toMillis(): number }
export interface NotificationPreferences { enabled: boolean; resolved: boolean }
export interface UserProfile {
  id: string; displayName: string; email: string; role: UserRole; preferredLanguage: string
  notificationPreferences: NotificationPreferences; createdAt: FirestoreTime
}
export interface Farm {
  id: string; name: string; ownerId: string; location?: string; expectedHerdSize: number
  createdAt: FirestoreTime; isDemo?: boolean
}
export interface FarmMembership {
  id: string; farmId: string; userId: string; role: UserRole; createdAt: FirestoreTime
}
export interface Camera {
  id: string; farmId: string; name: string; streamUrl: string; annotatedStreamUrl?: string
  status: MonitoringState; lastHeartbeat?: FirestoreTime; sourceType: SourceType
}
export interface HerdStatus {
  farmId: string; cameraId: string; detectedCowCount: number; separatedCowCount: number
  monitoringStatus: MonitoringState; lastUpdated: FirestoreTime; detections?: DetectionBox[]
}
export interface DetectionBox {
  trackingId: string; x: number; y: number; width: number; height: number; separated: boolean
}
export interface DeviceToken {
  userId: string; token: string; platform: 'web' | 'mobile'; createdAt: FirestoreTime; lastUpdated: FirestoreTime
}
export interface Incident {
  id: string; title: string; farm: string; camera: string; trackingId: string; status: AlertStatus
  detectedAt: number; durationMinutes: number; description: string; screenshot?: string; seen: boolean
}
