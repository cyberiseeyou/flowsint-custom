import { Type, Share2, Folder, ArrowRight } from 'lucide-react'
import { TooltipState } from '../utils/types'

interface GraphTooltipProps {
  tooltip: TooltipState
}

export const GraphTooltip: React.FC<GraphTooltipProps> = ({ tooltip }) => {
  if (!tooltip.visible || !tooltip.data) return null

  // Collapsed collection (virtual) node: Maltego-style grouped-node card
  // listing every member node so the investigator can see what is grouped
  // inside without expanding. Read-only (pointer-events-none).
  if (tooltip.data.collectionMembers) {
    const members = tooltip.data.collectionMembers
    const memberTypes = tooltip.data.collectionMemberTypes ?? {}
    return (
      <div
        className="absolute z-20 bg-background border rounded-lg p-2.5 shadow-lg text-xs pointer-events-none w-[280px]"
        style={{
          left: tooltip.x,
          top: tooltip.y,
          transform: 'translate(-50%, -100%)'
        }}
      >
        <div className="flex items-center gap-1.5 mb-1.5">
          <span
            className="h-2.5 w-2.5 rounded-full shrink-0"
            style={{ backgroundColor: tooltip.data.collectionColor || '#8b5cf6' }}
          />
          <Folder className="h-3.5 w-3.5 text-muted-foreground shrink-0" />
          <span className="text-sm font-semibold truncate flex-1">{tooltip.data.label}</span>
          <span className="text-[10px] text-muted-foreground shrink-0">
            {tooltip.data.collectionMemberCount ?? members.length} member
            {(tooltip.data.collectionMemberCount ?? members.length) === 1 ? '' : 's'}
          </span>
        </div>
        {Object.keys(memberTypes).length > 0 && (
          <div className="flex flex-wrap gap-1 mb-1.5">
            {Object.entries(memberTypes).map(([type, count]) => (
              <span
                key={type}
                className="rounded-full bg-muted px-1.5 py-px text-[10px] text-muted-foreground"
              >
                {type} · {count}
              </span>
            ))}
          </div>
        )}
        <div className="max-h-56 overflow-y-auto space-y-0.5">
          {members.map((m) => (
            <div key={m.label + m.type} className="flex items-center gap-1.5 min-w-0">
              <ArrowRight className="h-3 w-3 text-muted-foreground/60 shrink-0" />
              <span className="truncate flex-1">{m.label}</span>
              <span className="text-[10px] text-muted-foreground shrink-0">{m.type}</span>
            </div>
          ))}
        </div>
        {(tooltip.data.collectionRelationshipCount ?? 0) > 0 && (
          <p className="text-[10px] text-muted-foreground mt-1.5">
            + {tooltip.data.collectionRelationshipCount} relationship
            {(tooltip.data.collectionRelationshipCount ?? 0) === 1 ? '' : 's'} in this collection
          </p>
        )}
      </div>
    )
  }

  return (
    <div
      className="absolute z-20 bg-background border rounded-lg p-2 shadow-lg text-xs pointer-events-none"
      style={{
        left: tooltip.x,
        top: tooltip.y,
        transform: 'translate(-50%, -100%)'
      }}
    >
      <div className="whitespace-pre-line truncate flex flex-col gap-1">
        <span className="text-md font-semibold">{tooltip.data.label}</span>
        <span className="flex items-center gap-1">
          <span className="flex items-center gap-1 opacity-60">
            <Type className="h-3 w-3" /> type:
          </span>{' '}
          <span className="font-medium">{tooltip.data.type}</span>
        </span>
        <span className="flex items-center gap-1">
          <span className="flex items-center gap-1 opacity-60">
            <Share2 className="h-3 w-3" /> connections:
          </span>{' '}
          <span className="font-medium">{tooltip.data.connections}</span>
        </span>
      </div>
    </div>
  )
}
