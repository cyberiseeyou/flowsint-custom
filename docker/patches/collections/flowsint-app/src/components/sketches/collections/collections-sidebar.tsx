import { memo, useCallback, useMemo, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue
} from '@/components/ui/select'
import {
  ChevronDown,
  ChevronRight,
  Filter,
  Folder,
  FolderOpen,
  Group,
  Pencil,
  Plus,
  Sparkles,
  Trash2,
  Ungroup,
  X
} from 'lucide-react'
import { toast } from 'sonner'
import { useGraphStore } from '@/stores/graph-store'
import { useCollectionStore, type Collection } from '@/stores/collection-store'
import { buildCollectionTree, type CollectionTreeNode } from '@/components/sketches/graph/utils/collection-graph-projection'
import { SuggestionReview } from './suggestion-review'
import { computeAddableItems } from './addable-selection'
import { useConfirm } from '@/components/use-confirm-dialog'
import { usePermissions } from '@/hooks/use-can'
import { cn } from '@/lib/utils'

const COLLECTION_COLORS = [
  '#8b5cf6',
  '#ef4444',
  '#f97316',
  '#eab308',
  '#22c55e',
  '#3b82f6',
  '#ec4899',
  '#14b8a6'
]

const descendantIds = (collectionId: string, collections: Collection[]): Set<string> => {
  const children = new Map<string, string[]>()
  collections.forEach((c) => {
    if (c.parent_collection_id) {
      const list = children.get(c.parent_collection_id) ?? []
      list.push(c.id)
      children.set(c.parent_collection_id, list)
    }
  })
  const found = new Set<string>()
  const walk = (id: string) => {
    ;(children.get(id) ?? []).forEach((childId) => {
      found.add(childId)
      walk(childId)
    })
  }
  walk(collectionId)
  return found
}

// --- Tree row ---

const TreeRow = memo(function TreeRow({
  node,
  depth,
  expanded,
  onToggleExpand
}: {
  node: CollectionTreeNode
  depth: number
  expanded: Record<string, boolean>
  onToggleExpand: (id: string) => void
}) {
  const { collection } = node
  const selectedCollectionId = useCollectionStore((s) => s.selectedCollectionId)
  const selectCollection = useCollectionStore((s) => s.selectCollection)
  const members = useCollectionStore((s) => s.membersByCollection[collection.id] ?? [])
  const collapsed = useCollectionStore((s) => !!s.collapsedIds[collection.id])
  const toggleCollapse = useCollectionStore((s) => s.toggleCollapse)
  const filterCollectionId = useCollectionStore((s) => s.filterCollectionId)
  const setFilterCollection = useCollectionStore((s) => s.setFilterCollection)
  const { canEdit } = usePermissions()

  const isSelected = selectedCollectionId === collection.id
  const isFiltered = filterCollectionId === collection.id
  const isExpanded = expanded[collection.id] ?? true
  const hasChildren = node.children.length > 0

  return (
    <div>
      <div
        className={cn(
          'group flex items-center gap-1 rounded-md px-1.5 py-1.5 cursor-pointer hover:bg-muted/50',
          isSelected && 'bg-muted/70'
        )}
        style={{ paddingLeft: `${depth * 14 + 6}px` }}
        onClick={() => selectCollection(collection.id)}
      >
        <button
          className="shrink-0 h-4 w-4 flex items-center justify-center text-muted-foreground"
          onClick={(e) => {
            e.stopPropagation()
            onToggleExpand(collection.id)
          }}
          aria-label={isExpanded ? 'Collapse' : 'Expand'}
        >
          {hasChildren ? (
            isExpanded ? (
              <ChevronDown className="h-3.5 w-3.5" />
            ) : (
              <ChevronRight className="h-3.5 w-3.5" />
            )
          ) : null}
        </button>
        <span
          className="h-2.5 w-2.5 rounded-full shrink-0"
          style={{ backgroundColor: collection.color || '#8b5cf6' }}
        />
        {isExpanded || !hasChildren ? (
          <FolderOpen className="h-3.5 w-3.5 text-muted-foreground shrink-0" />
        ) : (
          <Folder className="h-3.5 w-3.5 text-muted-foreground shrink-0" />
        )}
        <span className="text-sm truncate flex-1 min-w-0">{collection.name}</span>
        {collection.is_automatic && (
          <Badge variant="outline" className="text-[9px] px-1 py-0 shrink-0">
            auto
          </Badge>
        )}
        <Badge variant="secondary" className="text-[10px] px-1.5 py-0 shrink-0">
          {members.length}
        </Badge>
        <button
          className={cn(
            'shrink-0 h-5 w-5 flex items-center justify-center rounded hover:bg-muted text-muted-foreground',
            isFiltered && 'text-primary'
          )}
          title={isFiltered ? 'Show full graph' : 'Show only this collection'}
          onClick={(e) => {
            e.stopPropagation()
            setFilterCollection(isFiltered ? null : collection.id)
          }}
        >
          <Filter className="h-3 w-3" />
        </button>
        {canEdit && (
          <button
            className={cn(
              'shrink-0 h-5 w-5 flex items-center justify-center rounded hover:bg-muted text-muted-foreground',
              collapsed && 'text-primary'
            )}
            title={collapsed ? 'Expand in graph' : 'Collapse in graph'}
            onClick={(e) => {
              e.stopPropagation()
              toggleCollapse(collection.id)
            }}
          >
            {collapsed ? <Ungroup className="h-3 w-3" /> : <Group className="h-3 w-3" />}
          </button>
        )}
      </div>
      {isExpanded &&
        node.children.map((child) => (
          <TreeRow
            key={child.collection.id}
            node={child}
            depth={depth + 1}
            expanded={expanded}
            onToggleExpand={onToggleExpand}
          />
        ))}
    </div>
  )
})

// --- Selected collection detail ---

const CollectionDetail = memo(function CollectionDetail({
  collection
}: {
  collection: Collection
}) {
  const members = useCollectionStore((s) => s.membersByCollection[collection.id] ?? [])
  const collections = useCollectionStore((s) => s.collections)
  const updateCollection = useCollectionStore((s) => s.updateCollection)
  const deleteCollection = useCollectionStore((s) => s.deleteCollection)
  const moveCollection = useCollectionStore((s) => s.moveCollection)
  const addMember = useCollectionStore((s) => s.addMember)
  const removeMember = useCollectionStore((s) => s.removeMember)
  const saving = useCollectionStore((s) => s.saving)
  const selectedNodes = useGraphStore((s) => s.selectedNodes)
  const selectedEdges = useGraphStore((s) => s.selectedEdges)
  const currentNodeId = useGraphStore((s) => s.currentNodeId)
  const currentEdgeId = useGraphStore((s) => s.currentEdgeId)
  const nodes = useGraphStore((s) => s.nodes)
  const edges = useGraphStore((s) => s.edges)
  const { canEdit, canManage } = usePermissions()
  const { confirm } = useConfirm()
  const [renaming, setRenaming] = useState(false)
  const [nameDraft, setNameDraft] = useState(collection.name)

  const nodeByUuid = useMemo(
    () => new Map(nodes.filter((n) => n.uuid).map((n) => [n.uuid!, n])),
    [nodes]
  )
  const edgeByUuid = useMemo(
    () => new Map(edges.filter((e) => e.uuid).map((e) => [e.uuid!, e])),
    [edges]
  )

  const memberIds = useMemo(
    () => new Set(members.map((m) => `${m.member_type}:${m.member_id}`)),
    [members]
  )
  // Single-clicking a node/edge sets the inspector selection
  // (currentNodeId/currentEdgeId) and clears the multi-selection, so the
  // addable set is the union of both — otherwise the button never appears
  // for a single-clicked node.
  const currentNode = nodes.find((n) => n.id === currentNodeId) ?? null
  const currentEdge = edges.find((e) => e.id === currentEdgeId) ?? null
  const { addableNodes: selectableNodes, addableEdges: selectableEdges } =
    computeAddableItems(selectedNodes, selectedEdges, currentNode, currentEdge, memberIds)
  const addableCount = selectableNodes.length + selectableEdges.length

  const forbiddenParents = useMemo(() => {
    const descendants = descendantIds(collection.id, collections)
    descendants.add(collection.id)
    return descendants
  }, [collection.id, collections])

  const parentOptions = collections.filter((c) => !forbiddenParents.has(c.id))

  const handleAddSelected = useCallback(async () => {
    try {
      for (const node of selectableNodes) {
        await addMember(collection.id, 'node', node.uuid!)
      }
      for (const edge of selectableEdges) {
        await addMember(collection.id, 'relationship', edge.uuid!)
      }
      toast.success(
        `Added ${addableCount} item${addableCount === 1 ? '' : 's'} to "${collection.name}".`
      )
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Failed to add members.')
    }
  }, [selectableNodes, selectableEdges, addMember, collection.id, collection.name, addableCount])

  const handleDelete = useCallback(async () => {
    if (
      !(await confirm({
        title: `Delete collection "${collection.name}"?`,
        message:
          'Only the grouping is removed. Members, relationships, and evidence are kept — nothing investigative is deleted.'
      }))
    ) {
      return
    }
    try {
      await deleteCollection(collection.id)
      toast.success(`Collection "${collection.name}" deleted.`)
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Failed to delete collection.')
    }
  }, [collection.id, collection.name, confirm, deleteCollection])

  const handleRename = useCallback(async () => {
    const name = nameDraft.trim()
    if (!name || name === collection.name) {
      setRenaming(false)
      setNameDraft(collection.name)
      return
    }
    try {
      await updateCollection(collection.id, { name })
      setRenaming(false)
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Failed to rename collection.')
    }
  }, [nameDraft, collection.id, collection.name, updateCollection])

  return (
    <div className="rounded-lg border bg-card p-3 space-y-3">
      <div className="flex items-center gap-2">
        <span
          className="h-3 w-3 rounded-full shrink-0"
          style={{ backgroundColor: collection.color || '#8b5cf6' }}
        />
        {renaming ? (
          <Input
            value={nameDraft}
            onChange={(e) => setNameDraft(e.target.value)}
            onBlur={handleRename}
            onKeyDown={(e) => {
              if (e.key === 'Enter') e.currentTarget.blur()
              if (e.key === 'Escape') {
                setNameDraft(collection.name)
                setRenaming(false)
              }
            }}
            className="h-7 text-sm"
            autoFocus
          />
        ) : (
          <>
            <span className="text-sm font-medium truncate flex-1">{collection.name}</span>
            {canEdit && (
              <button
                className="h-5 w-5 flex items-center justify-center rounded hover:bg-muted text-muted-foreground"
                title="Rename"
                onClick={() => setRenaming(true)}
              >
                <Pencil className="h-3 w-3" />
              </button>
            )}
          </>
        )}
      </div>

      {collection.description && (
        <p className="text-xs text-muted-foreground">{collection.description}</p>
      )}

      <div>
        <p className="text-xs font-medium text-muted-foreground mb-1.5">
          Members ({members.length})
        </p>
        {members.length === 0 ? (
          <p className="text-xs text-muted-foreground">
            No members yet. Select nodes or relationships in the graph and add them here.
          </p>
        ) : (
          <div className="space-y-0.5 max-h-40 overflow-y-auto">
            {members.map((m) => {
              const label =
                m.member_type === 'node'
                  ? (nodeByUuid.get(m.member_id)?.nodeLabel ?? m.member_id.slice(0, 8))
                  : (edgeByUuid.get(m.member_id)?.label ?? m.member_id.slice(0, 8))
              return (
                <div
                  key={m.id}
                  className="group flex items-center gap-2 rounded px-1.5 py-1 hover:bg-muted/50"
                >
                  <span className="text-xs truncate flex-1">
                    {m.member_type === 'relationship' && '↔ '}
                    {label}
                  </span>
                  <Badge variant="outline" className="text-[9px] px-1 py-0 shrink-0">
                    {m.member_type}
                  </Badge>
                  {canEdit && (
                    <button
                      className="h-4 w-4 flex items-center justify-center rounded hover:bg-muted text-muted-foreground opacity-0 group-hover:opacity-100"
                      title="Remove from collection"
                      onClick={() => removeMember(collection.id, m.member_type, m.member_id)}
                    >
                      <X className="h-3 w-3" />
                    </button>
                  )}
                </div>
              )
            })}
          </div>
        )}
        {canEdit && addableCount > 0 && (
          <Button size="sm" variant="outline" className="h-7 mt-2 w-full" onClick={handleAddSelected} disabled={saving}>
            Add {addableCount} selected item{addableCount === 1 ? '' : 's'}
          </Button>
        )}
      </div>

      {canEdit && (
        <div className="flex items-center gap-2">
          <span className="text-xs text-muted-foreground shrink-0">Move under</span>
          <Select
            value={collection.parent_collection_id ?? 'top'}
            onValueChange={(value) =>
              moveCollection(collection.id, value === 'top' ? null : value)
            }
          >
            <SelectTrigger className="h-7 text-xs flex-1">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="top">Top level</SelectItem>
              {parentOptions.map((c) => (
                <SelectItem key={c.id} value={c.id}>
                  {c.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      )}

      {canManage && (
        <Button
          size="sm"
          variant="ghost"
          className="h-7 w-full text-destructive hover:text-destructive"
          onClick={handleDelete}
          disabled={saving}
        >
          <Trash2 className="h-3.5 w-3.5 mr-1" /> Delete collection
        </Button>
      )}
    </div>
  )
})

// --- Sidebar ---

export const CollectionsSidebar = memo(function CollectionsSidebar() {
  const collections = useCollectionStore((s) => s.collections)
  const selectedCollectionId = useCollectionStore((s) => s.selectedCollectionId)
  const filterCollectionId = useCollectionStore((s) => s.filterCollectionId)
  const setFilterCollection = useCollectionStore((s) => s.setFilterCollection)
  const suggestions = useCollectionStore((s) => s.suggestions)
  const loading = useCollectionStore((s) => s.loading)
  const saving = useCollectionStore((s) => s.saving)
  const error = useCollectionStore((s) => s.error)
  const createCollection = useCollectionStore((s) => s.createCollection)
  const generateSuggestions = useCollectionStore((s) => s.generateSuggestions)
  const acceptSuggestion = useCollectionStore((s) => s.acceptSuggestion)
  const rejectSuggestion = useCollectionStore((s) => s.rejectSuggestion)
  const { canCreate } = usePermissions()

  const [creating, setCreating] = useState(false)
  const [newName, setNewName] = useState('')
  const [newColor, setNewColor] = useState(COLLECTION_COLORS[0])
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})

  const tree = useMemo(() => buildCollectionTree(collections), [collections])
  const selectedCollection = collections.find((c) => c.id === selectedCollectionId) ?? null

  const toggleExpand = useCallback((id: string) => {
    setExpanded((prev) => ({ ...prev, [id]: !(prev[id] ?? true) }))
  }, [])

  const handleCreate = useCallback(async () => {
    const name = newName.trim()
    if (!name) return
    try {
      await createCollection({ name, color: newColor })
      setNewName('')
      setCreating(false)
      toast.success(`Collection "${name}" created.`)
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Failed to create collection.')
    }
  }, [newName, newColor, createCollection])

  const handleGenerate = useCallback(async () => {
    try {
      await generateSuggestions()
      toast.success('Suggestions generated.')
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Failed to generate suggestions.')
    }
  }, [generateSuggestions])

  return (
    <div className="bg-card p-4 h-full w-full overflow-y-auto flex flex-col gap-4">
      <div className="flex items-center gap-2">
        <span className="text-sm font-medium flex-1">Collections</span>
        {filterCollectionId && (
          <Button
            size="sm"
            variant="ghost"
            className="h-6 text-xs"
            onClick={() => setFilterCollection(null)}
          >
            <Filter className="h-3 w-3 mr-1" /> Clear filter
          </Button>
        )}
        {canCreate && (
          <Button
            size="sm"
            variant="outline"
            className="h-7"
            onClick={() => setCreating((v) => !v)}
          >
            <Plus className="h-3.5 w-3.5 mr-1" /> New
          </Button>
        )}
      </div>

      {creating && (
        <div className="rounded-lg border bg-muted/30 p-3 space-y-2">
          <Input
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') handleCreate()
              if (e.key === 'Escape') setCreating(false)
            }}
            placeholder="Collection name..."
            className="h-7 text-sm"
            autoFocus
          />
          <div className="flex items-center gap-1.5">
            {COLLECTION_COLORS.map((color) => (
              <button
                key={color}
                className={cn(
                  'h-5 w-5 rounded-full border-2',
                  newColor === color ? 'border-foreground' : 'border-transparent'
                )}
                style={{ backgroundColor: color }}
                onClick={() => setNewColor(color)}
                aria-label={`Color ${color}`}
              />
            ))}
          </div>
          <div className="flex gap-2">
            <Button size="sm" className="h-7 flex-1" onClick={handleCreate} disabled={!newName.trim() || saving}>
              Create
            </Button>
            <Button size="sm" variant="outline" className="h-7" onClick={() => setCreating(false)}>
              Cancel
            </Button>
          </div>
        </div>
      )}

      {error && (
        <p className="text-xs text-destructive bg-destructive/10 rounded-md px-2.5 py-2">
          {error}
        </p>
      )}

      {loading ? (
        <p className="text-xs text-muted-foreground">Loading collections...</p>
      ) : collections.length === 0 ? (
        <p className="text-xs text-muted-foreground">
          No collections yet. Create one to group related people, places, and evidence — the
          graph itself is never changed.
        </p>
      ) : (
        <div className="space-y-0.5">
          {tree.map((node) => (
            <TreeRow
              key={node.collection.id}
              node={node}
              depth={0}
              expanded={expanded}
              onToggleExpand={toggleExpand}
            />
          ))}
        </div>
      )}

      {selectedCollection && <CollectionDetail collection={selectedCollection} />}

      <div className="border-t pt-3">
        <div className="flex items-center justify-between mb-2">
          <span className="text-xs font-medium text-muted-foreground">Automatic suggestions</span>
          {canCreate && (
            <Button
              size="sm"
              variant="outline"
              className="h-6 text-xs"
              onClick={handleGenerate}
              disabled={saving}
            >
              <Sparkles className="h-3 w-3 mr-1" /> Generate
            </Button>
          )}
        </div>
        <SuggestionReview
          suggestions={suggestions}
          onAccept={async (id) => {
            try {
              await acceptSuggestion(id)
              toast.success('Suggestion accepted — collection created.')
            } catch (error) {
              toast.error(error instanceof Error ? error.message : 'Failed to accept suggestion.')
            }
          }}
          onReject={async (id) => {
            try {
              await rejectSuggestion(id)
            } catch (error) {
              toast.error(error instanceof Error ? error.message : 'Failed to reject suggestion.')
            }
          }}
          saving={saving}
        />
      </div>
    </div>
  )
})
