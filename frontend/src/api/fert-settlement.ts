/** 施肥结算域接口：回执、额度更正、时段、第二次安排与查核视图。 */
import { fetchJson, postJson } from './client'
import { listEntries } from './backend-service'
import type { EntryRow, PageResult } from '@/data/types'

export type FertActionResult = {
  ok: boolean
  message?: string
  duplicate?: boolean
  draft?: boolean
  entry?: EntryRow
  receipt?: EntryRow
  settlement?: EntryRow
  adjustment?: EntryRow
  state?: FertState
  available_at_handling?: number
  [key: string]: unknown
}

export type FertState = {
  地块?: string
  plot_key?: string
  批号?: string | null
  调整前批准?: number
  批准用量?: number
  使用量?: number
  已实用量?: number
  累计使用量?: number
  待录未用量?: number
  调整后剩余?: number
  已更正?: boolean
  已安排用量?: number
  草稿安排用量?: number
  可授权余量?: number
  办理时可落实量?: number
  结算状态?: string
  结算单?: EntryRow | null
  批次账户?: FertState[]
  approvals?: EntryRow[]
  receipts?: EntryRow[]
  adjustments?: EntryRow[]
  vouchers?: EntryRow[]
  slots?: EntryRow[]
  plot_row?: EntryRow | null
  [key: string]: unknown
}

function qs(params: Record<string, string | undefined>): string {
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') query.set(key, value)
  }
  const text = query.toString()
  return text ? `?${text}` : ''
}

export function listPlots(): Promise<PageResult> {
  return listEntries('plot')
}

export function fetchFertState(plot: string, batch?: string, date?: string): Promise<{ ok: boolean; state: FertState }> {
  return fetchJson(`/api/fertilizer-settlement/state${qs({ plot, batch, date })}`)
}

export function fetchPlotEntry(plotRef: string): Promise<{ ok: boolean; entry: Record<string, unknown> }> {
  return fetchJson(`/api/fertilizer-settlement/plots/${encodeURIComponent(plotRef)}/entry`)
}

export function listFertSlots(date?: string): Promise<{ ok: boolean; items: EntryRow[]; total: number }> {
  return fetchJson(`/api/fert-slots${qs({ date })}`)
}

export function createFertSlot(values: Record<string, string>): Promise<FertActionResult> {
  return postJson('/api/fert-slots', values)
}

export function listFertApprovals(plot?: string, batch?: string): Promise<{ ok: boolean; items: EntryRow[]; total: number }> {
  return fetchJson(`/api/fert-approvals${qs({ plot, batch })}`)
}

export function getFertApproval(id: number): Promise<{ ok: boolean; entry: EntryRow }> {
  return fetchJson(`/api/fert-approvals/${id}`)
}

export function createFertApproval(values: Record<string, string | boolean>): Promise<FertActionResult> {
  return postJson('/api/fert-approvals', values)
}

export function adjustFertApproval(id: number, values: Record<string, string>): Promise<FertActionResult> {
  return postJson(`/api/fert-approvals/${id}/adjust`, values)
}

export function issueFertApproval(id: number): Promise<FertActionResult> {
  return postJson(`/api/fert-approvals/${id}/issue`, {})
}

export function submitFertReceipt(values: Record<string, string | boolean>): Promise<FertActionResult> {
  return postJson('/api/fert-receipts', values)
}

export function submitDraftFertReceipt(id: number): Promise<FertActionResult> {
  return postJson(`/api/fert-receipts/${id}/submit`, {})
}

export function listFertVouchers(plot?: string, batch?: string): Promise<{ ok: boolean; items: EntryRow[]; total: number }> {
  return fetchJson(`/api/fert-settlements${qs({ plot, batch })}`)
}

export function createFertArrangement(values: Record<string, string | boolean>): Promise<FertActionResult> {
  return postJson('/api/fert-arrangements', values)
}

export function completeFertArrangement(id: number, values: Record<string, string>): Promise<FertActionResult> {
  return postJson(`/api/fert-arrangements/${id}/complete`, values)
}
