import { Type, Share2, Folder, ArrowRight, ShieldCheck, Layers } from 'lucide-react'
import { RolePromotionButtons, canPromoteNode } from '../role-promotion'
import { TooltipState } from '../utils/types'

interface GraphTooltipProps {
  tooltip: TooltipState
  /** Keep the card alive while the pointer is on it (promotion buttons). */
  onMouseEnter?: () => void
  onMouseLeave?: () => void
}

export const GraphTooltip: React.FC<GraphTooltipProps> = ({
  tooltip,
  onMouseEnter,
  onMouseLeave
}) => {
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

  const promotable = canPromoteNode(tooltip.data.node)
  return (
    <div
      className={`absolute z-20 bg-background border rounded-lg p-2 shadow-lg text-xs ${
        promotable ? 'pointer-events-auto' : 'pointer-events-none'
      }`}
      style={{
        left: tooltip.x,
        top: tooltip.y,
        transform: 'translate(-50%, -100%)'
      }}
      onMouseEnter={onMouseEnter}
      onMouseLeave={onMouseLeave}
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
        {tooltip.data.roleLabel && (
          <span className="flex items-center gap-1">
            <span className="flex items-center gap-1 opacity-60">
              <ShieldCheck className="h-3 w-3" /> role:
            </span>{' '}
            <span className="font-medium">{tooltip.data.roleLabel}</span>
          </span>
        )}
        {tooltip.data.bridgeCollectionNames &&
          tooltip.data.bridgeCollectionNames.length > 1 && (
            <span className="flex items-center gap-1">
              <span className="flex items-center gap-1 opacity-60">
                <Layers className="h-3 w-3" /> shared:
              </span>{' '}
              <span className="font-medium">
                {tooltip.data.bridgeCollectionNames.join(' + ')}
              </span>
            </span>
          )}
        {promotable && tooltip.data.node && (
          <div className="pt-1">
            <RolePromotionButtons node={tooltip.data.node} compact />
          </div>
        )}
      </div>
    </div>
  )
}
