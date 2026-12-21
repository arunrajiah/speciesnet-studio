export type ExportFormat = 'csv' | 'json' | 'wi-csv' | 'wdx' | 'camtrap-dp'

export interface WdxParams {
  latitude?: number
  longitude?: number
  utcOffset?: string
  reviewedOnly: boolean
  /** Camtrap DP only: the person or organisation publishing the package. */
  contributor?: string
  /** Camtrap DP only: data licence, an SPDX id GBIF accepts. */
  license?: CamtrapLicense
}

export type CamtrapLicense = 'CC0-1.0' | 'CC-BY-4.0' | 'CC-BY-NC-4.0'


function wdxQuery(p: WdxParams): string {
  const q = new URLSearchParams({ reviewed_only: String(p.reviewedOnly) })
  if (p.latitude !== undefined) q.set('latitude', String(p.latitude))
  if (p.longitude !== undefined) q.set('longitude', String(p.longitude))
  if (p.utcOffset) q.set('utc_offset', p.utcOffset)
  if (p.contributor) q.set('contributor', p.contributor)
  if (p.license) q.set('license', p.license)
  return `&${q}`
}

/** Formats that take a location, a camera clock offset and "reviewed images only". */
export function takesLocation(format: ExportFormat): boolean {
  return format === 'wdx' || format === 'camtrap-dp'
}

const FILE_SUFFIX: Record<ExportFormat, string> = {
  csv: '.csv',
  json: '.json',
  'wi-csv': '_wildlife_insights.csv',
  wdx: '.wdx.ndjson',
  'camtrap-dp': '_camtrap_dp.zip',
}

export function exportUrl(collectionId: number, format: ExportFormat, wdx?: WdxParams): string {
  return `/api/collections/${collectionId}/export?format=${format}${takesLocation(format) && wdx ? wdxQuery(wdx) : ''}`
}

export async function triggerDownload(collectionId: number, format: ExportFormat, wdx?: WdxParams): Promise<void> {
  const url = exportUrl(collectionId, format, wdx)
  const res = await fetch(url)
  if (!res.ok) {
    const body = await res.json().catch(() => ({}))
    throw new Error(body.detail ?? `Export failed: ${res.statusText}`)
  }
  const blob = await res.blob()
  const objectUrl = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = objectUrl
  a.download = `collection_${collectionId}${FILE_SUFFIX[format]}`
  a.click()
  URL.revokeObjectURL(objectUrl)
}

export interface SendResult {
  sent: number
  skipped: Record<string, number>
  result: { received: number; inserted: number; updated: number; rejected: number } | null
}

/** Sends the collection to Wildlife Network as WDX. An empty key means: use the key saved in Studio's settings. */
export async function sendToWildNetwork(collectionId: number, apiKey: string, wdx: WdxParams): Promise<SendResult> {
  const res = await fetch(`/api/collections/${collectionId}/send-wdx`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({
      api_key: apiKey || undefined,
      latitude: wdx.latitude,
      longitude: wdx.longitude,
      utc_offset: wdx.utcOffset || undefined,
      reviewed_only: wdx.reviewedOnly,
    }),
  })
  const body = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(body.detail ?? `Send failed: ${res.statusText}`)
  return body as SendResult
}
