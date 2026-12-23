import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, CheckSquare, ImageIcon, Layers, LayoutGrid, Map, Play } from 'lucide-react'
import { lazy, Suspense, useMemo, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { getCollection } from '../api/collections'
import { startInference } from '../api/inference'
import { batchReview, listItems, listLabels, listSequences } from '../api/items'
import { AutoReviewDialog } from '../components/AutoReviewDialog'
import { ExportDialog } from '../components/ExportDialog'
import { FilterSidebar } from '../components/FilterSidebar'
import { Gallery } from '../components/Gallery'
import { ImportPredictionsDialog } from '../components/ImportPredictionsDialog'
import { InferenceProgressDialog } from '../components/InferenceProgressDialog'
import { ReviewerNameDialog } from '../components/ReviewerNameDialog'
import { SequenceDialog } from '../components/SequenceDialog'
import { StatsBar } from '../components/StatsBar'
import { useFilterParams } from '../hooks/useFilterParams'
import { useReviewerName } from '../hooks/useReviewerName'
import type { ItemRead, SequenceRead } from '../types/item'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'

const BURST_GAPS = [
  { seconds: 30, label: '30 s' },
  { seconds: 60, label: '1 min' },
  { seconds: 120, label: '2 min' },
  { seconds: 300, label: '5 min' },
]

const MapView = lazy(() => import('../components/MapView').then((m) => ({ default: m.MapView })))

export default function CollectionDetail() {
  const { id } = useParams<{ id: string }>()
  const collectionId = Number(id)
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const [jobId, setJobId] = useState<string | null>(null)
  const [dialogOpen, setDialogOpen] = useState(false)
  const [filters, setFilters] = useFilterParams()
  const [selectionMode, setSelectionMode] = useState(false)
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set())
  const [viewMode, setViewMode] = useState<'gallery' | 'map'>('gallery')
  const [reviewerName] = useReviewerName()
  const [groupBursts, setGroupBursts] = useState(false)
  const [burstGap, setBurstGap] = useState(60)
  const [openSequenceId, setOpenSequenceId] = useState<string | null>(null)

  const { data: collection, isLoading, isError } = useQuery({
    queryKey: ['collections', collectionId],
    queryFn: () => getCollection(collectionId),
    enabled: !isNaN(collectionId),
  })

  const hasItems = !isNaN(collectionId) && !!collection && collection.item_count > 0

  const { data: items = [] } = useQuery({
    queryKey: ['items', collectionId, filters],
    queryFn: () => listItems(collectionId, filters),
    enabled: hasItems && !groupBursts,
  })

  const { data: sequences = [] } = useQuery({
    queryKey: ['sequences', collectionId, filters, burstGap],
    queryFn: () => listSequences(collectionId, filters, burstGap),
    enabled: hasItems && groupBursts,
  })

  // In burst mode the gallery shows one cover photo per burst, carrying the burst's
  // summary label and status. A burst counts as reviewed only when every photo is.
  const bursts = useMemo(() => {
    const byCover = new globalThis.Map<number, SequenceRead>()
    const covers: ItemRead[] = []
    const counts = new globalThis.Map<number, number>()
    for (const seq of sequences) {
      const cover = seq.items.find((i) => i.id === seq.cover_id) ?? seq.items[0]
      if (!cover) continue
      byCover.set(cover.id, seq)
      counts.set(cover.id, seq.item_count)
      covers.push({
        ...cover,
        top_label: seq.top_label,
        top_confidence: seq.top_confidence,
        review_status: seq.review_status === 'mixed' ? 'unreviewed' : seq.review_status,
      })
    }
    return { byCover, covers, counts }
  }, [sequences])

  const openSequence = sequences.find((s) => s.id === openSequenceId) ?? null

  const { data: labels = [] } = useQuery({
    queryKey: ['labels', collectionId],
    queryFn: () => listLabels(collectionId),
    enabled: !isNaN(collectionId),
  })

  const inferenceMutation = useMutation({
    mutationFn: () => startInference(collectionId),
    onSuccess: (data) => {
      setJobId(data.job_id)
      setDialogOpen(true)
    },
  })

  const batchMutation = useMutation({
    mutationFn: (vars: { status: 'confirmed' | 'flagged' }) =>
      batchReview(Array.from(selectedIds), { ...vars, reviewer_name: reviewerName || undefined }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['items', collectionId] })
      queryClient.invalidateQueries({ queryKey: ['sequences', collectionId] })
      queryClient.invalidateQueries({ queryKey: ['stats', collectionId] })
      setSelectedIds(new Set())
    },
  })

  const handleDialogClose = () => {
    setDialogOpen(false)
    queryClient.invalidateQueries({ queryKey: ['collections', collectionId] })
    queryClient.invalidateQueries({ queryKey: ['items', collectionId] })
  }

  const openItem = (itemId: number) => {
    navigate(`/collections/${collectionId}/items/${itemId}`)
  }

  const handleItemClick = (item: ItemRead) => {
    const seq = groupBursts ? bursts.byCover.get(item.id) : undefined
    if (seq && (seq.item_count > 1 || seq.clip)) {
      setOpenSequenceId(seq.id)
    } else {
      openItem(item.id)
    }
  }

  // Selecting a burst's cover selects every photo in the burst.
  const handleToggleSelect = (id: number) => {
    const ids = (groupBursts && bursts.byCover.get(id)?.items.map((i) => i.id)) || [id]
    setSelectedIds((prev) => {
      const next = new Set(prev)
      const selecting = !next.has(id)
      for (const i of ids) {
        if (selecting) next.add(i)
        else next.delete(i)
      }
      return next
    })
  }

  const handleToggleBursts = () => {
    setGroupBursts((prev) => !prev)
    setSelectedIds(new Set())
  }

  const handleToggleSelectionMode = () => {
    setSelectionMode((prev) => {
      if (prev) {
        setSelectedIds(new Set())
      }
      return !prev
    })
  }

  if (isLoading) {
    return (
      <div className="flex h-screen flex-col">
        <div className="flex items-center gap-4 border-b px-6 py-4">
          <Skeleton className="h-8 w-8 rounded-md" />
          <Skeleton className="h-6 w-64" />
          <Skeleton className="ml-auto h-8 w-24" />
          <Skeleton className="h-8 w-32" />
        </div>
        <div className="flex flex-1 overflow-hidden">
          <Skeleton className="w-56 border-r" />
          <div className="flex-1 p-4">
            <div className="grid gap-2 grid-cols-[repeat(auto-fill,minmax(220px,1fr))]">
              {Array.from({ length: 16 }).map((_, i) => (
                <Skeleton key={i} className="aspect-square rounded-md" />
              ))}
            </div>
          </div>
        </div>
      </div>
    )
  }

  if (isError || !collection) {
    return (
      <div className="container py-10 space-y-4">
        <Button variant="ghost" asChild>
          <Link to="/collections">
            <ArrowLeft className="mr-2 h-4 w-4" aria-hidden="true" />
            Back
          </Link>
        </Button>
        <p className="text-destructive">Collection not found.</p>
      </div>
    )
  }

  return (
    <div className="flex h-screen flex-col">
      {/* header */}
      <div className="flex items-center gap-4 border-b px-6 py-4">
        <Button variant="ghost" size="icon" asChild aria-label="Back to collections">
          <Link to="/collections">
            <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          </Link>
        </Button>
        <div className="flex-1 min-w-0">
          <h1 className="text-xl font-bold tracking-tight truncate">{collection.name}</h1>
          <p className="text-xs text-muted-foreground truncate">{collection.source_folder}</p>
        </div>
        <Badge variant="secondary">{collection.item_count} images</Badge>
        <ReviewerNameDialog />

        {/* View toggle */}
        <div className="flex rounded-md border overflow-hidden shrink-0" role="group" aria-label="View mode">
          <Button
            variant={viewMode === 'gallery' ? 'secondary' : 'ghost'}
            size="sm"
            className="rounded-none border-0"
            onClick={() => { setViewMode('gallery'); setSelectionMode(false); setSelectedIds(new Set()) }}
            aria-pressed={viewMode === 'gallery'}
            aria-label="Gallery view"
          >
            <LayoutGrid className="h-4 w-4" aria-hidden="true" />
          </Button>
          <Button
            variant={viewMode === 'map' ? 'secondary' : 'ghost'}
            size="sm"
            className="rounded-none border-0 border-l"
            onClick={() => { setViewMode('map'); setSelectionMode(false); setSelectedIds(new Set()) }}
            aria-pressed={viewMode === 'map'}
            aria-label="Map view"
          >
            <Map className="h-4 w-4" aria-hidden="true" />
          </Button>
        </div>

        {viewMode === 'gallery' && (
          <div className="flex items-center gap-1 shrink-0">
            <Button
              variant={groupBursts ? 'secondary' : 'outline'}
              onClick={handleToggleBursts}
              aria-pressed={groupBursts}
              title="Group photos from the same camera taken close together, and frames from the same video clip"
            >
              <Layers className="mr-2 h-4 w-4" aria-hidden="true" />
              Bursts
            </Button>
            {groupBursts && (
              <select
                className="h-9 rounded-md border border-input bg-background px-2 text-sm"
                value={burstGap}
                onChange={(e) => setBurstGap(Number(e.target.value))}
                aria-label="Start a new burst after a gap of"
                title="Start a new burst after a gap of"
              >
                {BURST_GAPS.map((g) => (
                  <option key={g.seconds} value={g.seconds}>
                    {g.label}
                  </option>
                ))}
              </select>
            )}
          </div>
        )}
        <ImportPredictionsDialog collectionId={collectionId} />
        <AutoReviewDialog collectionId={collectionId} />
        <ExportDialog collectionId={collectionId} collectionName={collection.name} />
        {viewMode === 'gallery' && (
          <Button
            variant={selectionMode ? 'secondary' : 'outline'}
            onClick={handleToggleSelectionMode}
            aria-pressed={selectionMode}
            aria-label={selectionMode ? 'Cancel selection mode' : 'Enter selection mode'}
          >
            <CheckSquare className="mr-2 h-4 w-4" aria-hidden="true" />
            {selectionMode ? 'Cancel' : 'Select'}
          </Button>
        )}
        <Button
          onClick={() => inferenceMutation.mutate()}
          disabled={inferenceMutation.isPending || collection.item_count === 0}
          aria-label="Run inference on this collection"
        >
          <Play className="mr-2 h-4 w-4" aria-hidden="true" />
          Run inference
        </Button>
      </div>

      {/* stats bar */}
      {collection.item_count > 0 && <StatsBar collectionId={collectionId} />}

      {/* body */}
      <div className="flex flex-1 overflow-hidden">
        {viewMode === 'gallery' && (
          <FilterSidebar labels={labels} filters={filters} onChange={setFilters} />
        )}

        <div className="flex flex-col flex-1 overflow-hidden">
          {/* bulk action toolbar */}
          {selectionMode && (
            <div className="flex items-center gap-3 border-b bg-background px-4 py-2 sticky top-0 z-10">
              <span className="text-sm font-medium">
                {selectedIds.size} {groupBursts ? 'photos ' : ''}selected
              </span>
              <Button
                size="sm"
                variant="secondary"
                disabled={selectedIds.size === 0 || batchMutation.isPending}
                onClick={() => batchMutation.mutate({ status: 'confirmed' })}
              >
                Approve all
              </Button>
              <Button
                size="sm"
                variant="secondary"
                disabled={selectedIds.size === 0 || batchMutation.isPending}
                onClick={() => batchMutation.mutate({ status: 'flagged' })}
              >
                Flag all
              </Button>
              <button
                type="button"
                className="text-sm text-muted-foreground underline underline-offset-2 hover:text-foreground"
                onClick={() => setSelectedIds(new Set())}
              >
                Clear selection
              </button>
            </div>
          )}

          <div className="flex-1 overflow-hidden">
            {collection.item_count === 0 ? (
              <div className="flex flex-col items-center justify-center h-full space-y-3 text-center p-4">
                <ImageIcon className="h-12 w-12 text-muted-foreground" aria-hidden="true" />
                <p className="text-muted-foreground">
                  Ingestion is running in the background. Images will appear here shortly.
                </p>
              </div>
            ) : viewMode === 'gallery' ? (
              <div className="h-full overflow-hidden p-4">
                <Gallery
                  items={groupBursts ? bursts.covers : items}
                  onItemClick={handleItemClick}
                  selectionMode={selectionMode}
                  selectedIds={selectedIds}
                  onToggleSelect={handleToggleSelect}
                  burstCounts={groupBursts ? bursts.counts : undefined}
                />
              </div>
            ) : (
              <Suspense fallback={<div className="flex items-center justify-center h-full text-muted-foreground text-sm">Loading map…</div>}>
                <MapView collectionId={collectionId} />
              </Suspense>
            )}
          </div>
        </div>
      </div>

      <SequenceDialog
        collectionId={collectionId}
        sequence={openSequence}
        onClose={() => setOpenSequenceId(null)}
        onOpenItem={openItem}
      />

      {jobId && (
        <InferenceProgressDialog
          jobId={jobId}
          open={dialogOpen}
          onClose={handleDialogClose}
        />
      )}
    </div>
  )
}
