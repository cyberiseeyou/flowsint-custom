import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { MinimalTiptapEditor } from '@/components/analyses/editor'
import { analysisService } from '@/api/analysis-service'
import type { Analysis } from '@/types'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import {
  PlusIcon,
  Trash2,
  ChevronDown,
  ChevronsRight,
  Download,
  ExternalLink,
  Link2,
  MoreVertical,
  Presentation
} from 'lucide-react'
import { toast } from 'sonner'
import { useKeyboardShortcut } from '@/hooks/use-keyboard-shortcut'
import { SHORTCUTS } from '@/lib/keyboard-shortcuts'
import { useConfirm } from '../use-confirm-dialog'
import { Editor } from '@tiptap/core'
import { Link, useParams } from '@tanstack/react-router'
import { useLayoutStore } from '@/stores/layout-store'
import { usePermissions } from '@/hooks/use-can'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger
} from '@/components/ui/dropdown-menu'
import { queryKeys } from '@/api/query-keys'
import { useCreateAnalysis } from '@/hooks/use-create-analysis'
import { SaveStatusBadge } from '@/components/shared/save-status-badge'
import { useCoordinationStore, type DossierCitation } from '@/stores/coordination-store'
import { useGraphStore } from '@/stores/graph-store'
import { evidenceEdgeIdsFor, focusEntities } from '@/lib/entity-focus'
import { openPanel } from '@/components/sketches/workspace/workspace-actions'
import {
  buildEntityNameIndex,
  extractDossierClaims
} from '@/components/sketches/timeline/timeline-utils'

/** Render a queued citation as tiptap content (mention + cited fact). */
const citationContent = (citation: DossierCitation) => {
  const sourceParts = [
    citation.source ? `Source: ${citation.source}` : null,
    citation.sourceReportedAt ? `reported ${citation.sourceReportedAt}` : null,
    citation.collectedAt ? `collected ${citation.collectedAt}` : null
  ].filter(Boolean)
  const bracket = sourceParts.length
    ? ` [${sourceParts.join('; ')}]`
    : ' [Source: graph record]'
  const value =
    citation.value && citation.value.length > 240
      ? `${citation.value.slice(0, 240)}…`
      : citation.value
  const fact = citation.property
    ? ` — ${citation.property}: ${value ?? ''}${bracket}`
    : ` (${citation.nodeType})${bracket}`
  return {
    type: 'paragraph',
    content: [
      {
        type: 'mention',
        attrs: {
          nodeId: citation.nodeId,
          nodeUuid: citation.nodeUuid,
          nodeLabel: citation.nodeLabel,
          nodeType: citation.nodeType,
          nodeIcon: citation.nodeIcon ?? null,
          nodeImage: citation.nodeImage ?? null
        }
      },
      { type: 'text', text: fact }
    ]
  }
}

interface AnalysisEditorProps {
  // Core data
  analysis: Analysis | null
  investigationId: string
  ownerId?: string

  // Callbacks
  onAnalysisUpdate?: (analysis: Analysis) => void
  onAnalysisDelete?: (analysisId: string) => void
  onAnalysisCreate?: (investigationId: string) => void
  onAnalysisSelect?: (analysisId: string) => void

  // UI customization
  showHeader?: boolean
  showActions?: boolean
  showToolbar?: boolean
  showAnalysisSelector?: boolean
  showNavigation?: boolean
  className?: string

  // Loading states
  isLoading?: boolean
  isRefetching?: boolean

  // Analysis list for selector
  analyses?: Analysis[]
  currentAnalysisId?: string | null
}

export const AnalysisEditor = ({
  analysis,
  investigationId,
  onAnalysisUpdate,
  onAnalysisDelete,
  onAnalysisCreate,
  onAnalysisSelect,
  showHeader = true,
  showActions = true,
  showAnalysisSelector = false,
  showNavigation = false,
  className = '',
  isLoading = false,
  analyses = [],
  currentAnalysisId,
  showToolbar = false
}: AnalysisEditorProps) => {
  const { confirm } = useConfirm()
  const { canEdit } = usePermissions()
  const toggleAnalysis = useLayoutStore((s) => s.toggleAnalysis)
  const { investigationId: routeInvestigationId, type, id: routeId } = useParams({
    strict: false
  }) as {
    investigationId: string
    type: string
    id?: string
  }
  const sketchId = type === 'graph' ? routeId : undefined
  const graphNodes = useGraphStore((s) => s.nodes)
  const dossierInsert = useCoordinationStore((s) => s.dossierInsert)
  const clearDossierInsert = useCoordinationStore((s) => s.clearDossierInsert)
  const openBriefing = useCoordinationStore((s) => s.openBriefing)
  const [showClaims, setShowClaims] = useState(true)
  const lastSelectionRef = useRef<{ from: number; to: number } | null>(null)
  const consumedInsertRef = useRef(0)
  const queryClient = useQueryClient()
  // State/refs for editor
  const editorContentRef = useRef<any>('')
  const editorContentAnalysisRef = useRef<string | null>(null)
  const [titleValue, setTitleValue] = useState('')
  const [editor, setEditor] = useState<Editor | undefined>(undefined)
  const [isEditingTitle, setIsEditingTitle] = useState(false)
  const [saveStatus, setSaveStatus] = useState<'saved' | 'saving' | 'unsaved'>('saved')
  // Debounced save function

  const createMutation = useCreateAnalysis(routeInvestigationId, onAnalysisCreate)

  const debouncedSave = useCallback(
    debounce(() => {
      if (analysis) {
        setSaveStatus('saving')
        saveMutation.mutate({})
      }
    }, 1000), // 1 second delay
    [analysis?.id]
  )

  // Handle editor content changes
  const handleEditorChange = useCallback(
    (value: any) => {
      editorContentRef.current = value
      editorContentAnalysisRef.current = analysis?.id ?? null
      if (analysis) {
        setSaveStatus('unsaved')
        debouncedSave()
      }
    },
    [analysis?.id, debouncedSave]
  )

  // --- Dossier coordination (Wave 3 F3) ---
  const claims = useMemo(() => {
    // Editor content only counts for the analysis it came from;
    // after switching analyses the ref can hold the previous doc.
    const liveContent =
      editorContentAnalysisRef.current === analysis?.id
        ? editorContentRef.current
        : null
    const content = (liveContent || analysis?.content) as any
    let doc = content
    if (typeof content === 'string') {
      try {
        doc = JSON.parse(content)
      } catch {
        return []
      }
    }
    if (!doc || typeof doc !== 'object') return []
    return extractDossierClaims(doc, buildEntityNameIndex(graphNodes))
  }, [analysis?.content, graphNodes, saveStatus])

  const nodeLabelById = useMemo(() => {
    const map = new Map<string, string>()
    graphNodes.forEach((n) => map.set(n.id, n.nodeLabel))
    return map
  }, [graphNodes])

  const focusClaim = useCallback(
    (nodeIds: string[]) => {
      focusEntities({
        sketchId,
        nodeIds,
        edgeIds: evidenceEdgeIdsFor(nodeIds),
        focusNodeId: nodeIds[0],
        inspectorTab: 'evidence',
        depth: 1
      })
    },
    [sketchId]
  )

  // Track the last cursor position so "Add to dossier" lands there.
  useEffect(() => {
    if (!editor) return
    const track = () => {
      const { from, to } = editor.state.selection
      lastSelectionRef.current = { from, to }
    }
    editor.on('selectionUpdate', track)
    return () => {
      editor.off('selectionUpdate', track)
    }
  }, [editor])

  // Consume queued "Add to dossier" citations.
  useEffect(() => {
    if (!dossierInsert || !editor || !analysis || !canEdit) return
    if (consumedInsertRef.current === dossierInsert.nonce) return
    consumedInsertRef.current = dossierInsert.nonce
    const content = citationContent(dossierInsert.citation)
    const selection = lastSelectionRef.current
    const docSize = editor.state.doc.content.size
    const at =
      selection && selection.from > 0 && selection.from <= docSize
        ? selection
        : { from: docSize, to: docSize }
    editor.chain().focus().insertContentAt(at, content).run()
    clearDossierInsert()
    toast.success(`Cited fact added to "${analysis.title || 'Untitled Analysis'}"`)
  }, [dossierInsert, editor, analysis, canEdit, clearDossierInsert])

  // Clickable entity decorations inside the editor text.
  const handleEditorClick = useCallback(
    (e: React.MouseEvent) => {
      const el = (e.target as HTMLElement).closest?.('[data-node-id]')
      const nodeId = el?.getAttribute('data-node-id')
      if (nodeId) focusClaim([nodeId])
    },
    [focusClaim]
  )

  // Debounce function
  function debounce(func: Function, wait: number) {
    let timeout: NodeJS.Timeout
    return function executedFunction(...args: any[]) {
      const later = () => {
        clearTimeout(timeout)
        func(...args)
      }
      clearTimeout(timeout)
      timeout = setTimeout(later, wait)
    }
  }

  const saveMutation = useMutation({
    mutationFn: async (updated: Partial<Analysis>) => {
      if (!analysis) return
      return analysisService.update(
        analysis.id,
        JSON.stringify({
          ...analysis,
          ...updated,
          content: editorContentRef.current
        })
      )
    },
    onSuccess: async (data) => {
      // Use more specific query invalidation with query key factory
      queryClient.setQueryData(
        queryKeys.analyses.byInvestigation(investigationId || ''),
        (oldData: Analysis[] | undefined) => {
          if (!oldData) return oldData
          return oldData.map((item) => (item.id === data.id ? data : item))
        }
      )
      onAnalysisUpdate?.(data)
      setSaveStatus('saved')
    },
    onError: (error) => {
      toast.error(
        'Failed to save analysis: ' + (error instanceof Error ? error.message : 'Unknown error')
      )
      setSaveStatus('unsaved')
    }
  })

  const deleteMutation = useMutation({
    mutationFn: async (id: string) => {
      return analysisService.delete(id)
    },
    onSuccess: async () => {
      queryClient.invalidateQueries({
        queryKey: queryKeys.analyses.byInvestigation(investigationId || '')
      })
      onAnalysisDelete?.(investigationId)
      toast.success('Analysis deleted')
    },
    onError: (error) => {
      toast.error(
        'Failed to delete analysis: ' + (error instanceof Error ? error.message : 'Unknown error')
      )
    }
  })

  const updateTitleMutation = useMutation({
    mutationFn: async (newTitle: string) => {
      if (!analysis) return
      return analysisService.update(
        analysis.id,
        JSON.stringify({
          ...analysis,
          title: newTitle
        })
      )
    },
    onSuccess: async (data) => {
      // Use more specific query invalidation
      queryClient.setQueryData(['analyses', investigationId], (oldData: Analysis[] | undefined) => {
        if (!oldData) return oldData
        return oldData.map((item) => (item.id === data.id ? data : item))
      })
      onAnalysisUpdate?.(data)
      toast.success('Title updated')
    },
    onError: (error) => {
      toast.error(
        'Failed to update title: ' + (error instanceof Error ? error.message : 'Unknown error')
      )
    }
  })

  // Handle title update
  const handleTitleUpdate = (newTitle: string) => {
    if (!analysis || newTitle === analysis.title) return
    setTitleValue(newTitle)
    updateTitleMutation.mutate(newTitle)
    setIsEditingTitle(false)
  }

  const deleteAnalysis = async () => {
    if (!analysis?.id) {
      toast.error('No analysis selected')
      return
    }
    if (
      !(await confirm({
        title: 'Delete analysis',
        message: 'Are you sure you want to delete this analysis?'
      }))
    ) {
      return
    }
    deleteMutation.mutate(analysis.id)
  }

  const handleManualSave = () => {
    if (analysis) {
      setSaveStatus('saving')
      saveMutation.mutate({})
    }
  }

  // Update non-editor UI when analysis changes (avoid resetting content on same doc)
  useEffect(() => {
    if (analysis) {
      setTitleValue(analysis.title || '')
      setSaveStatus('saved')
    } else {
      setTitleValue('')
      setSaveStatus('saved')
      if (editor) {
        editor.commands.setContent('')
      }
    }
  }, [analysis?.id, analysis?.title, editor])

  useKeyboardShortcut({
    ...SHORTCUTS.save.spec,
    callback: () => {
      handleManualSave()
    }
  })

  if (isLoading) {
    return <Skeleton className="h-full w-full" />
  }

  return (
    <div className={`flex flex-col h-full w-full overflow-y-auto bg-card ${className}`}>
      {/* Header */}
      {showHeader && (
        <div className="bg-card/70 sticky top-0 z-10 backdrop-blur-sm h-10 border-b w-full flex items-center justify-between">
          <div className="flex items-center justify-between p-3 w-full">
            {/* Left section with navigation and title */}
            <div className="flex items-center gap-3 flex-1 min-w-0">
              {showNavigation && type !== 'analysis' && (
                <Button className="h-8 w-8" variant="ghost" onClick={toggleAnalysis}>
                  <ChevronsRight className="opacity-70" />
                </Button>
              )}

              {/* Analysis Selector */}
              {showAnalysisSelector && analyses && analyses.length > 0 && (
                <Popover>
                  <PopoverTrigger asChild>
                    <div>
                      <Button variant="ghost" size="icon" className="h-8 w-8">
                        <ChevronDown className="h-4 w-4 opacity-70" />
                      </Button>
                    </div>
                  </PopoverTrigger>
                  <PopoverContent
                    className="w-[200px] max-h-[300px] overflow-y-auto truncate text-ellipsis p-0"
                    align="start"
                  >
                    <div className="flex flex-col truncate text-ellipsis">
                      {analyses.map((analysisItem) => (
                        <Button
                          key={analysisItem.id}
                          variant="ghost"
                          className="justify-start px-2 py-1.5 h-auto truncate text-ellipsis"
                          onClick={() => onAnalysisSelect?.(analysisItem.id)}
                        >
                          <div className="flex flex-col items-start truncate text-ellipsis">
                            <span className="font-medium truncate text-ellipsis">
                              {analysisItem.title || 'Untitled'}
                            </span>
                            <span className="text-xs text-muted-foreground">
                              {analysisItem.id === currentAnalysisId
                                ? 'Current'
                                : 'Switch to this analysis'}
                            </span>
                          </div>
                        </Button>
                      ))}
                    </div>
                  </PopoverContent>
                </Popover>
              )}

              {/* Title section */}
              <div className="flex items-center gap-2 flex-1 min-w-0">
                {canEdit && isEditingTitle ? (
                  <input
                    className="text-md font-medium bg-transparent outline-none border-none p-0 m-0 w-full"
                    value={titleValue}
                    onChange={(e) => setTitleValue(e.target.value)}
                    onBlur={() => {
                      handleTitleUpdate(titleValue)
                      setIsEditingTitle(false)
                    }}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        handleTitleUpdate(titleValue)
                        setIsEditingTitle(false)
                      } else if (e.key === 'Escape') {
                        setIsEditingTitle(false)
                        setTitleValue(analysis?.title || '')
                      }
                    }}
                    autoFocus
                  />
                ) : (
                  <span
                    className={`text-md font-medium truncate min-w-0 flex-1 ${canEdit ? 'cursor-pointer hover:text-primary' : ''}`}
                    onClick={canEdit ? () => setIsEditingTitle(true) : undefined}
                  >
                    {titleValue || 'Untitled Analysis'}
                  </span>
                )}
              </div>
            </div>

            {/* Action buttons */}
            {showActions && canEdit && (
              <div className="flex items-center gap-1">
                <SaveStatusBadge status={saveStatus} />
                {sketchId && (
                  <Button
                    size="sm"
                    variant="ghost"
                    className="h-8 px-2 text-xs"
                    title="Briefing mode — step through timeline highlights"
                    onClick={() => {
                      openPanel('graph')
                      openBriefing(0)
                    }}
                  >
                    <Presentation className="mr-1 h-4 w-4" /> Briefing
                  </Button>
                )}
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <div>
                      <Button size="icon" variant="ghost" className="h-8 w-8">
                        <MoreVertical className="w-4 h-4 opacity-70" strokeWidth={1.5} />
                      </Button>
                    </div>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    {analysis && type !== 'analysis' && (
                      <DropdownMenuItem asChild>
                        <Link
                          to="/dashboard/investigations/$investigationId/$type/$id"
                          params={{
                            investigationId: routeInvestigationId || investigationId,
                            type: 'analysis',
                            id: analysis.id
                          }}
                        >
                          <ExternalLink className="w-4 h-4 mr-2" strokeWidth={1.5} />
                          Open in full page
                        </Link>
                      </DropdownMenuItem>
                    )}

                    {type !== 'analysis' && (
                      <DropdownMenuItem
                        onClick={() => createMutation.mutate()}
                        disabled={createMutation.isPending}
                      >
                        <PlusIcon className="w-4 h-4 mr-2" strokeWidth={1.5} />
                        New analysis
                      </DropdownMenuItem>
                    )}
                    {analysis && (
                      <>
                        <DropdownMenuSeparator />
                        <DropdownMenuItem
                          onClick={async () => {
                            try {
                              await analysisService.downloadMarkdown(
                                analysis.id,
                                analysis.title
                              )
                              toast.success('Markdown downloaded.')
                            } catch (error) {
                              toast.error(
                                error instanceof Error
                                  ? error.message
                                  : 'Failed to download Markdown.'
                              )
                            }
                          }}
                        >
                          <Download className="w-4 h-4 mr-2" strokeWidth={1.5} />
                          Download Markdown
                        </DropdownMenuItem>
                        <DropdownMenuItem
                          onClick={deleteAnalysis}
                          disabled={deleteMutation.isPending}
                          variant="destructive"
                        >
                          <Trash2 className="w-4 h-4 mr-2" strokeWidth={1.5} />
                          Delete analysis
                        </DropdownMenuItem>
                      </>
                    )}
                  </DropdownMenuContent>
                </DropdownMenu>
              </div>
            )}
          </div>
        </div>
      )}

      {/* Editor */}
      <div className="flex-1 min-h-0 flex flex-col" onClick={handleEditorClick}>
        {analysis ? (
          <div className="h-full w-full overflow-y-auto">
            <MinimalTiptapEditor
              key={analysis.id}
              immediatelyRender={true}
              value={(function getInitialContent() {
                const content = analysis.content as any
                if (typeof content === 'string') {
                  try {
                    return JSON.parse(content)
                  } catch {
                    return content || ''
                  }
                }
                return content || ''
              })()}
              onChange={canEdit ? handleEditorChange : undefined}
              className="w-full h-full"
              editorContentClassName="p-5 min-h-[300px]"
              output="json"
              placeholder={canEdit ? 'Enter your analysis...' : ''}
              autofocus={canEdit}
              showToolbar={canEdit && showToolbar}
              editorClassName="focus:outline-hidden"
              onEditorReady={setEditor}
              editable={canEdit}
            />
          </div>
        ) : (
          <div className="flex flex-col items-center justify-center h-full text-muted-foreground space-y-3">
            <div>No analysis selected.</div>
            {canEdit && (
              <Button
                className="shadow-none"
                variant="outline"
                onClick={() => createMutation.mutate()}
                disabled={createMutation.isPending}
              >
                <PlusIcon className="w-4 h-4 mr-2" strokeWidth={1.5} />
                Create your first analysis
              </Button>
            )}
          </div>
        )}
      </div>

      {/* Linked claims: dossier facts wired to the graph */}
      {analysis && claims.length > 0 && (
        <div className="shrink-0 border-t">
          <button
            className="flex w-full items-center gap-2 px-3 py-2 text-left text-xs font-medium hover:bg-muted/50"
            onClick={() => setShowClaims((v) => !v)}
          >
            <Link2 className="h-3.5 w-3.5 text-muted-foreground" />
            Linked claims ({claims.length})
            <span className="text-muted-foreground">
              click a claim to highlight its evidence on the graph
            </span>
            <ChevronDown
              className={`ml-auto h-3.5 w-3.5 transition-transform ${showClaims ? '' : '-rotate-90'}`}
            />
          </button>
          {showClaims && (
            <div className="max-h-56 overflow-y-auto px-2 pb-2">
              {claims.map((claim) => (
                <div
                  key={claim.id}
                  className="cursor-pointer rounded-md px-2 py-1.5 hover:bg-muted/60"
                  onClick={() => focusClaim(claim.nodeIds)}
                  title="Highlight this claim's entities and evidence"
                >
                  <div className="text-[10px] uppercase tracking-wide text-muted-foreground">
                    {claim.section}
                  </div>
                  <p className="line-clamp-2 text-xs">{claim.text}</p>
                  <div className="mt-1 flex flex-wrap gap-1">
                    {claim.nodeIds.map((nodeId) => (
                      <button
                        key={nodeId}
                        className="rounded-full border px-2 py-0.5 text-[11px] hover:bg-muted"
                        onClick={(e) => {
                          e.stopPropagation()
                          focusClaim([nodeId])
                        }}
                      >
                        {nodeLabelById.get(nodeId) ?? 'Entity'}
                      </button>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
