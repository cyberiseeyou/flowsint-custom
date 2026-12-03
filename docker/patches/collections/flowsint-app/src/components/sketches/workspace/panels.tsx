import { lazy, memo, Suspense, useState } from 'react'
import { ArrowDownToLineIcon } from 'lucide-react'
import { toast } from 'sonner'
import { cn } from '@/lib/utils'
import { useGraphStore } from '@/stores/graph-store'
import { usePermissions } from '@/hooks/use-can'
import { useActionItems } from '@/hooks/use-action-items'
import { findActionItemByKey } from '@/lib/action-items'
import GraphMain from '../graph/components/graph-main'
import { Toolbar } from '../toolbar'
import NodesTable from '@/components/table'
import MapPanel from '@/components/map/map-panel'
import NodesPanel from '../graph/panels/nodes-panel'
import SelectedItemsPanel from '../graph/panels/selected-items-panel'
import { ItemsPanel } from '../graph/panels/items-panel'
import { CollectionsSidebar } from '@/components/sketches/collections/collections-sidebar'
import { ReviewPanel } from '@/components/sketches/review/review-panel'
import { ActivityPanel } from '@/components/sketches/activity/activity-panel'
import { EnricherTreePanel } from '@/components/sketches/enrichers/enricher-tree-panel'
import DetailsPanel from '@/components/sketches/details-panel/details-panel'
import EdgeDetailsPanel from '@/components/sketches/details-panel/edge-details-panel'
import { AnalysisPanel } from '@/components/analyses/notes-panel'
import AnalysisList from '@/components/analyses/analyses-list'
import FlowNavigation from '@/components/flows/flow-navigation'
import { LogPanel } from '@/components/layout/log-panel'
import { ChatPanelContent } from '@/components/chat/chat-panel-content'
import { TimelinePanel } from '@/components/sketches/timeline/timeline-panel'
import Loader from '@/components/loader'
import {
  ResizableHandle,
  ResizablePanel,
  ResizablePanelGroup
} from '@/components/ui/resizable'
import { useLayoutStore } from '@/stores/layout-store'
import { closePanel } from './workspace-actions'

const RelationshipsTable = lazy(() => import('@/components/table/relationships-view'))

const PanelFallback = () => (
  <div className="h-full w-full flex items-center justify-center">
    <Loader />
  </div>
)

const DragOverlay = memo(({ isDragging }: { isDragging: boolean }) => (
  <div
    className={cn(
      'absolute flex items-center justify-center inset-0 bg-background/80 backdrop-blur-sm gap-1',
      'opacity-0 pointer-events-none transition-opacity duration-200 z-10',
      isDragging && 'opacity-100 pointer-events-auto'
    )}
  >
    <p className="font-medium">Drop here to add node</p>
    <ArrowDownToLineIcon className="opacity-60" />
  </div>
))
DragOverlay.displayName = 'DragOverlay'

/**
 * Center graph panel: toolbar + force graph canvas. Drag-and-drop
 * node creation from the Add panel lives here. With dockview's
 * `defaultRenderer="always"` this component stays mounted while its
 * tab is hidden, so pan/zoom/selection survive panel moves.
 */
export const GraphPanelView = ({ isLoading }: { isLoading: boolean }) => {
  const { canCreate } = usePermissions()
  const handleOpenFormModal = useGraphStore((s) => s.handleOpenFormModal)
  const { actionItems, isLoading: isLoadingActionItems } = useActionItems()
  const [isDraggingOver, setIsDraggingOver] = useState(false)

  const handleDragOver = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    setIsDraggingOver(true)
  }
  const handleDragEnter = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    setIsDraggingOver(true)
  }
  const handleDragLeave = () => setIsDraggingOver(false)
  const handleDrop = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    setIsDraggingOver(false)
    if (isLoadingActionItems || !actionItems) {
      toast.error('Sorry, an error occured. Please try again.')
      return
    }
    const data = e.dataTransfer.getData('text/plain')
    if (data) {
      try {
        const parsedData = JSON.parse(data)
        handleOpenFormModal(findActionItemByKey(parsedData.itemKey, actionItems))
      } catch {
        return
      }
    }
  }

  return (
    <div
      onDragOver={canCreate ? handleDragOver : undefined}
      onDragEnter={canCreate ? handleDragEnter : undefined}
      onDragLeave={canCreate ? handleDragLeave : undefined}
      onDrop={canCreate ? handleDrop : undefined}
      className="h-full w-full flex flex-col relative outline-2 outline-transparent bg-background"
    >
      <Toolbar isLoading={isLoading} />
      <div className="flex-1 min-h-0">
        <GraphMain />
      </div>
      <DragOverlay isDragging={isDraggingOver} />
    </div>
  )
}

export const TablePanelView = () => (
  <div className="h-full w-full min-h-0">
    <NodesTable />
  </div>
)

export const MapPanelView = () => (
  <div className="h-full w-full min-h-0">
    <MapPanel />
  </div>
)

export const RelationshipsPanelView = () => (
  <div className="h-full w-full min-h-0">
    <Suspense fallback={<PanelFallback />}>
      <RelationshipsTable />
    </Suspense>
  </div>
)

export const EntitiesPanelView = () => {
  const nodes = useGraphStore((s) => s.nodes)
  const selectedNodes = useGraphStore((s) => s.selectedNodes)
  const selectedNodesSome = selectedNodes.length > 0
  return (
    <div className="h-full w-full flex flex-col min-h-0 min-w-0 overflow-hidden">
      <ResizablePanelGroup
        autoSaveId="workspace-entities"
        direction="vertical"
        className="flex-1 min-h-0 flex w-full flex-col"
      >
        {selectedNodesSome && (
          <>
            <ResizablePanel
              order={2}
              id="infos"
              defaultSize={30}
              className="flex flex-col w-full overflow-hidden min-h-0 min-w-0"
            >
              <SelectedItemsPanel />
            </ResizablePanel>
            <ResizableHandle />
          </>
        )}
        <ResizablePanel
          order={3}
          id="nodes"
          defaultSize={40}
          className="flex flex-col overflow-hidden min-h-0 min-w-0"
        >
          <NodesPanel nodes={nodes} />
        </ResizablePanel>
      </ResizablePanelGroup>
    </div>
  )
}

export const CollectionsPanelView = () => (
  <div className="h-full w-full flex flex-col min-h-0 min-w-0 overflow-hidden">
    <CollectionsSidebar />
  </div>
)

export const ReviewPanelView = () => (
  <div className="h-full w-full flex flex-col min-h-0 min-w-0 overflow-hidden">
    <ReviewPanel />
  </div>
)

export const ActivityPanelView = () => (
  <div className="h-full w-full flex flex-col min-h-0 min-w-0 overflow-hidden">
    <ActivityPanel />
  </div>
)

export const EnrichersPanelView = () => (
  <div className="h-full w-full flex flex-col min-h-0 min-w-0 overflow-hidden">
    <EnricherTreePanel />
  </div>
)

export const AddPanelView = () => (
  <div className="h-full w-full overflow-hidden min-h-0">
    <ItemsPanel />
  </div>
)

/**
 * Inspector panel. Intentionally NOT memoized (same rationale as the
 * old fixed-slot section in root.layout): the panels memoize
 * themselves, and rebuilding this section per render avoids stale
 * mount-time permission rendering.
 */
export const DetailsPanelView = () => {
  const currentNodeId = useGraphStore((s) => s.currentNodeId)
  const currentEdgeId = useGraphStore((s) => s.currentEdgeId)
  const hasNode = !!currentNodeId
  const hasEdge = !!currentEdgeId

  if (!hasNode && !hasEdge) {
    return (
      <div className="h-full w-full flex items-center justify-center p-6">
        <p className="text-sm text-muted-foreground text-center">
          Select a node or relationship on the graph to inspect it here.
        </p>
      </div>
    )
  }

  if (hasNode && hasEdge) {
    return (
      <ResizablePanelGroup direction="vertical" className="h-full">
        <ResizablePanel defaultSize={70} minSize={30}>
          <DetailsPanel />
        </ResizablePanel>
        <ResizableHandle withHandle />
        <ResizablePanel defaultSize={30} minSize={20}>
          <EdgeDetailsPanel />
        </ResizablePanel>
      </ResizablePanelGroup>
    )
  }

  return hasNode ? <DetailsPanel /> : <EdgeDetailsPanel />
}

export const NotesPanelView = () => (
  <div className="h-full w-full min-h-0">
    <AnalysisPanel />
  </div>
)

export const ChatPanelView = () => {
  const closeChat = useLayoutStore((s) => s.closeChat)
  return (
    <div className="h-full w-full min-h-0 bg-card">
      <ChatPanelContent
        onClose={() => {
          closePanel('chat')
          closeChat()
        }}
      />
    </div>
  )
}

export const ConsolePanelView = () => (
  <div className="h-full w-full min-h-0">
    <LogPanel />
  </div>
)

export const AnalysesPanelView = () => (
  <div className="h-full w-full min-h-0 overflow-hidden">
    <AnalysisList />
  </div>
)

export const FlowsPanelView = () => (
  <div className="h-full w-full min-h-0">
    <FlowNavigation />
  </div>
)

export const TimelinePanelView = () => (
  <div className="h-full w-full min-h-0 overflow-hidden">
    <TimelinePanel />
  </div>
)
