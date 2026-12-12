export type Page = 'home' | 'live' | 'alerts' | 'settings'
export type AlertStatus = 'DETECTED' | 'CONFIRMED' | 'ACKNOWLEDGED' | 'RESOLVED'
export type MonitoringStatus = 'normal' | 'attention' | 'multiple' | 'offline' | 'waiting'
export interface Incident {
  id: string; title: string; farm: string; camera: string; trackingId: string; status: AlertStatus
  detectedAt: number; durationMinutes: number; description: string; seen: boolean
}
