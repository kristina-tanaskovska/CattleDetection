export type Page = 'home' | 'health' | 'live' | 'alerts' | 'settings'
export type AlertStatus = 'DETECTED' | 'CONFIRMED' | 'ACKNOWLEDGED' | 'RESOLVED'
export type MonitoringStatus = 'normal' | 'attention' | 'multiple' | 'offline' | 'waiting'
export interface HealthTrack {
  track_id: string
  status: 'possible_mobility_issue' | 'no_flag_in_observed_gait' | 'insufficient_evidence'
  reason: string
  time_seconds: number
  window_seconds: number
  samples: number
  view_fraction: number
  movement_proxy: number | null
  flags: string[]
  features: Record<string, number | null>
}
export interface HealthReport {
  frames: number
  pose_inferences: number
  elapsed_seconds: number
  pose_model: string
  tracks: HealthTrack[]
  limitations: string
}
export interface HealthCheckState {
  status: 'idle' | 'running' | 'completed' | 'error'
  updatedAt: number
  videoAvailable: boolean
  analyzerReady: boolean
  report: HealthReport | null
  error: string
}
export interface Incident {
  id: string; title: string; farm: string; camera: string; trackingId: string; status: AlertStatus
  detectedAt: number; durationMinutes: number; description: string; seen: boolean
}
