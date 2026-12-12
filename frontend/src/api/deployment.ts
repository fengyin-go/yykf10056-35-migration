/** 部署核验联：节点角色、实际写入的主实例与排队提交追踪。 */
import { fetchJson, request } from './client'

export type DeployNode = {
  node_id: string
  node_name: string
  base_url: string
  role: 'active' | 'standby'
  last_heartbeat: number
  started_at: number
}

export type DeploymentStatus = {
  ok: boolean
  node_id: string
  node_name: string
  base_url: string
  role: 'active' | 'standby'
  writable: boolean
  db_path: string
  active: DeployNode | null
  nodes: DeployNode[]
  queued_outbox: number
  server_time: number
  ttl_seconds: number
}

export type OutboxItem = {
  id: number
  module: string
  entry_id: number | null
  action: string | null
  status: 'queued' | 'done' | 'failed' | 'discarded'
  origin_node: string
  attempts: number
  last_error: string | null
  result: { ok: boolean; message: string } | null
}

export async function fetchDeploymentStatus(): Promise<DeploymentStatus> {
  return fetchJson<DeploymentStatus>('/api/deployment/status')
}

export async function fetchOutbox(statusFilter?: string): Promise<{ items: OutboxItem[] }> {
  const query = statusFilter ? `?status_filter=${encodeURIComponent(statusFilter)}` : ''
  return fetchJson<{ items: OutboxItem[] }>(`/api/deployment/outbox${query}`)
}

/** 凭原排队编号追查这笔提交当前处在什么位置。 */
export async function fetchOutboxItem(id: number): Promise<OutboxItem> {
  return fetchJson<OutboxItem>(`/api/deployment/outbox/${id}`)
}

export async function takeOver(token: string): Promise<DeploymentStatus> {
  const response = await request('/api/deployment/takeover', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Deploy-Token': token },
  })
  if (!response.ok) throw new Error('接管被拒绝，请核对部署令牌')
  return response.json()
}

export async function retryOutbox(id: number, token: string): Promise<OutboxItem> {
  const response = await request(`/api/deployment/outbox/${id}/retry`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Deploy-Token': token },
  })
  if (!response.ok) throw new Error('重投被拒绝，请核对部署令牌')
  return response.json()
}
