import { useCallback, useEffect } from 'react'
import { useGraphStore } from '@/stores/graph-store'
import { useDeclutterStore } from '@/stores/graph-declutter-store'
// import { useCreateOnPaste } from './use-create-on-paste'
import { useKeyboardShortcut } from '@/hooks/use-keyboard-shortcut'
import { isMac } from '@/lib/utils'
import { SHORTCUTS, matchesShortcut } from '@/lib/keyboard-shortcuts'

const isTypingTarget = (target: EventTarget | null): boolean => {
  if (!(target instanceof HTMLElement)) return false
  const tag = target.tagName
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable
}

export const useKeyboardEvents = (sketchId: string | undefined) => {
  const setSelectedNodes = useGraphStore((s) => s.setSelectedNodes)
  const filteredNodes = useGraphStore((s) => s.filteredNodes)

  const handleCheckAll = useCallback(() => {
    setSelectedNodes(filteredNodes)
  }, [filteredNodes, setSelectedNodes])

  // useCreateOnPaste(sketchId)
  // Ctrl+A selects graph nodes, but text fields keep native
  // select-all (ignoreWhenTyping).
  useKeyboardShortcut({
    ...SHORTCUTS.selectAllNodes.spec,
    ignoreWhenTyping: true,
    callback: handleCheckAll
  })

  // Declutter keys: F focuses the current/selected node; Esc exits
  // focus. Guarded so typing in chat/search/inputs never triggers them
  // and open dialogs keep their own Escape handling.
  useEffect(() => {
    if (!sketchId) return
    const handleKeyDown = (event: KeyboardEvent) => {
      if (isTypingTarget(event.target)) return
      const declutter = useDeclutterStore.getState()
      const sketchDeclutter = declutter.getSketch(sketchId)

      if (matchesShortcut(event, SHORTCUTS.exitFocus.spec, isMac)) {
        if (!sketchDeclutter.focus) return
        if (document.querySelector('[role="dialog"][data-state="open"]')) return
        declutter.setFocus(sketchId, null)
        return
      }

      if (matchesShortcut(event, SHORTCUTS.focusNode.spec, isMac)) {
        const graphState = useGraphStore.getState()
        const targetId =
          graphState.currentNodeId ?? graphState.selectedNodes[0]?.id ?? null
        if (!targetId) return
        event.preventDefault()
        declutter.setFocus(sketchId, {
          nodeId: targetId,
          depth: sketchDeclutter.focus?.depth ?? 2
        })
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [sketchId])
}
