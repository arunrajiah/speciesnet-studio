import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, Flag, Pencil } from 'lucide-react'
import { useId, useState } from 'react'
import { batchReview, listLabels } from '../api/items'
import { useReviewerName } from '../hooks/useReviewerName'
import { formatClipTime } from '../lib/utils'
import type { ReviewStatus, SequenceRead } from '../types/item'
import { Alert } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'

interface Props {
  collectionId: number
  sequence: SequenceRead | null
  onClose: () => void
  onOpenItem: (itemId: number) => void
}

function timeRange(seq: SequenceRead): string {
  if (!seq.start) return 'No capture time'
  const start = new Date(seq.start)
  const day = start.toLocaleDateString()
  const from = start.toLocaleTimeString()
  if (!seq.end || seq.end === seq.start) return `${day}, ${from}`
  return `${day}, ${from} to ${new Date(seq.end).toLocaleTimeString()}`
}

const NOT_ANIMAL = new Set(['blank', 'human', 'vehicle'])

/** Common name of a SpeciesNet label ("uuid;class;...;leopard" or plain "leopard"). */
function commonName(label: string | null): string {
  return (label ?? '').split(';').pop()!.trim().toLowerCase()
}

/** Review every photo in a burst at once. */
export function SequenceDialog({ collectionId, sequence, onClose, onOpenItem }: Props) {
  const queryClient = useQueryClient()
  const [reviewerName] = useReviewerName()
  const [species, setSpecies] = useState('')
  const listId = useId()

  const { data: labels = [] } = useQuery({
    queryKey: ['labels', collectionId],
    queryFn: () => listLabels(collectionId),
    enabled: sequence !== null,
  })

  // A species override goes to the animal photos only, so empty frames at the
  // start or end of a burst are not exported as sightings. A burst with no
  // animal photo at all takes the override on every photo.
  const items = sequence?.items ?? []
  const animalItems = items.filter((i) => !NOT_ANIMAL.has(commonName(i.top_label)))
  const overrideItems = animalItems.length > 0 ? animalItems : items
  const keptCount = items.length - overrideItems.length

  const mutation = useMutation({
    mutationFn: (status: ReviewStatus) =>
      batchReview((status === 'overridden' ? overrideItems : items).map((i) => i.id), {
        status,
        override_label: status === 'overridden' ? species.trim() : undefined,
        reviewer_name: reviewerName || undefined,
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['items', collectionId] })
      queryClient.invalidateQueries({ queryKey: ['sequences', collectionId] })
      queryClient.invalidateQueries({ queryKey: ['stats', collectionId] })
      setSpecies('')
      onClose()
    },
  })

  function handleOpenChange(next: boolean) {
    if (!next) {
      setSpecies('')
      mutation.reset()
      onClose()
    }
  }

  const count = sequence?.item_count ?? 0

  return (
    <Dialog open={sequence !== null} onOpenChange={handleOpenChange}>
      <DialogContent className="sm:max-w-3xl">
        {sequence && (
          <>
            <DialogHeader>
              <DialogTitle>
                {sequence.clip
                  ? `Video clip ${sequence.clip}`
                  : `Burst of ${count} photo${count !== 1 ? 's' : ''}`}
              </DialogTitle>
              <DialogDescription>
                Camera {sequence.camera === '.' ? '(top folder)' : sequence.camera},{' '}
                {timeRange(sequence)}.{' '}
                {sequence.clip
                  ? `${count} frame${count !== 1 ? 's' : ''} taken from the clip. Approve and Flag apply to every frame.`
                  : 'Approve and Flag apply to every photo in the burst.'}
              </DialogDescription>
            </DialogHeader>

            <div className="flex flex-wrap items-center gap-2 text-sm">
              <span className="text-muted-foreground">Most likely</span>
              <Badge variant="secondary">{sequence.top_label ?? 'unknown'}</Badge>
              {sequence.top_confidence !== null && (
                <span className="tabular-nums">{Math.round(sequence.top_confidence * 100)}%</span>
              )}
              {sequence.review_status === 'mixed' && (
                <Badge variant="outline">Some photos already reviewed differently</Badge>
              )}
            </div>

            <div className="grid max-h-[50vh] grid-cols-[repeat(auto-fill,minmax(140px,1fr))] gap-2 overflow-auto">
              {sequence.items.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => onOpenItem(item.id)}
                  className="group relative aspect-square overflow-hidden rounded-md bg-muted focus:outline-none focus:ring-2 focus:ring-ring"
                  aria-label={`Open ${item.filename}`}
                >
                  {item.thumbnail_url ? (
                    <img
                      src={item.thumbnail_url}
                      alt={item.filename}
                      className="h-full w-full object-cover"
                      loading="lazy"
                    />
                  ) : (
                    <div className="flex h-full items-center justify-center text-xs text-muted-foreground">
                      No image
                    </div>
                  )}
                  {item.clip_name && (
                    <div className="absolute left-1 top-1 rounded bg-black/70 px-1.5 py-0.5 text-xs text-white">
                      {formatClipTime(item.clip_time)}
                    </div>
                  )}
                  <div className="absolute bottom-1 left-1 right-1 flex justify-between rounded bg-black/70 px-1.5 py-0.5 text-xs text-white">
                    <span className="truncate">{item.top_label ?? 'unknown'}</span>
                    <span className="ml-1 shrink-0">
                      {item.top_confidence !== null
                        ? `${Math.round(item.top_confidence * 100)}%`
                        : ''}
                    </span>
                  </div>
                </button>
              ))}
            </div>

            <div className="space-y-2">
              <Label htmlFor={`${listId}-species`}>
                {keptCount > 0 ? 'Set one species for the animal photos' : 'Set one species for the whole burst'}
              </Label>
              <div className="flex gap-2">
                <Input
                  id={`${listId}-species`}
                  list={listId}
                  value={species}
                  onChange={(e) => setSpecies(e.target.value)}
                  placeholder="e.g. leopard"
                />
                <datalist id={listId}>
                  {labels.map((l) => (
                    <option key={l} value={l} />
                  ))}
                </datalist>
                <Button
                  variant="outline"
                  disabled={!species.trim() || mutation.isPending}
                  onClick={() => mutation.mutate('overridden')}
                >
                  <Pencil className="mr-2 h-4 w-4" aria-hidden="true" />
                  Apply to {overrideItems.length}
                </Button>
              </div>
              {keptCount > 0 && (
                <p className="text-xs text-muted-foreground">
                  {keptCount} blank, human or vehicle photo{keptCount !== 1 ? 's keep their' : ' keeps its'} own
                  label.
                </p>
              )}
            </div>

            {mutation.isError && (
              <Alert variant="destructive" className="text-sm">
                {mutation.error instanceof Error
                  ? mutation.error.message
                  : 'Review failed. Please try again.'}
              </Alert>
            )}

            <DialogFooter className="gap-2">
              <Button variant="outline" onClick={() => handleOpenChange(false)}>
                Cancel
              </Button>
              <Button
                variant="secondary"
                disabled={mutation.isPending}
                onClick={() => mutation.mutate('flagged')}
              >
                <Flag className="mr-2 h-4 w-4" aria-hidden="true" />
                Flag all
              </Button>
              <Button disabled={mutation.isPending} onClick={() => mutation.mutate('confirmed')}>
                <Check className="mr-2 h-4 w-4" aria-hidden="true" />
                Approve all {count}
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  )
}
