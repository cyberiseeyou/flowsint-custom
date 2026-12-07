import { isMac } from '@/lib/utils'
import { useEffect } from 'react'
import { matchesShortcut, type ShortcutSpec } from '@/lib/keyboard-shortcuts'

type ShortcutOptions = ShortcutSpec & {
  callback: () => void
  /**
   * When true, the shortcut does not fire while the user is typing in
   * an input, textarea, select, or contentEditable element, so the
   * field keeps its native key behavior (e.g. Ctrl+A select-all).
   */
  ignoreWhenTyping?: boolean
}

const isTypingTarget = (target: EventTarget | null): boolean => {
  if (!(target instanceof HTMLElement)) return false
  const tag = target.tagName
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable
}

/**
 * Register a global keyboard shortcut. Matching is exact (see
 * `matchesShortcut`): unspecified modifiers must be absent, so richer
 * browser combos such as Ctrl+Shift+J or Ctrl+Shift+B pass through to
 * Chrome instead of firing an app handler. Callers should pass a spec
 * from the central registry (`SHORTCUTS` in `@/lib/keyboard-shortcuts`)
 * so handlers and hint text share one definition.
 */
export function useKeyboardShortcut(options: ShortcutOptions) {
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (options.ignoreWhenTyping && isTypingTarget(event.target)) return
      if (!matchesShortcut(event, options, isMac)) return
      event.preventDefault()
      options.callback()
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => {
      window.removeEventListener('keydown', handleKeyDown)
    }
  }, [options, isMac])
  return { isMac }
}
