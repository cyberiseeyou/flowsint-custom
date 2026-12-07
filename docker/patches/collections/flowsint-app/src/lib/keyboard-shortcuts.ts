/**
 * Central keyboard-shortcut registry — the single source of truth for
 * every global Flowsint shortcut. Handlers register `SHORTCUTS[id].spec`
 * with `useKeyboardShortcut` (or test events with `matchesShortcut`),
 * and every hint surface (Settings → Keyboard Shortcuts, menus,
 * tooltips, command-palette text) renders `shortcutLabel(id, isMac)`
 * from the same definitions, so a remap can never drift between the
 * handler and the documentation.
 *
 * Chrome-conflict policy (audit 2026-12-07). No assigned combo may be
 * a Chrome-reserved shortcut:
 *
 * - Non-interceptable browser combos (Ctrl/Cmd+T/N/W, Ctrl+Shift+T/N/W,
 *   Ctrl+Tab, Ctrl+1…9, Ctrl+PageUp/PageDown) are never assigned.
 * - Interceptable-but-reserved browser functions (Ctrl+P print,
 *   Ctrl+J downloads, Ctrl+D bookmark, Ctrl+S save page, Ctrl+F find,
 *   Ctrl+L address bar, Ctrl+G/Ctrl+Shift+G find next/previous,
 *   Ctrl+E omnibox search, Ctrl+Shift+J/I/C DevTools, Ctrl+Shift+B
 *   bookmarks bar, Ctrl+Shift+O bookmark manager) are not hijacked;
 *   the app action moves to a non-reserved combo instead.
 * - Alt+1…9 is not assigned: ChromeOS and Firefox switch tabs with it.
 *   Workspace presets use Alt+Shift+1…5 (matched by `code`, because
 *   Shift turns the digit key into a symbol on most layouts).
 * - Ctrl+K is the one deliberate exception: Chrome's omnibox-search
 *   default is preventable, and Ctrl+K is the de-facto command-palette
 *   convention across web apps. The palette handler calls
 *   `preventDefault`, so Chrome never sees the combo.
 * - Editing-standard combos (Ctrl+A/Z/Y) stay, scoped to the graph
 *   and guarded so text fields keep their native behavior.
 *
 * `isChromeReservedShortcut` encodes this policy and is asserted over
 * the whole registry in `keyboard-shortcuts.test.ts`.
 */

/** Modifier + key combination for one shortcut. Unspecified modifiers must be absent (exact matching). */
export interface ShortcutSpec {
  /** `KeyboardEvent.key` value, matched case-insensitively (e.g. `'k'`, `'/'`, `'escape'`). */
  key?: string
  /** `KeyboardEvent.code` value (e.g. `'Digit1'`); takes precedence over `key` when set. */
  code?: string
  /** Ctrl on Windows/Linux, Cmd on macOS. */
  ctrlOrCmd?: boolean
  alt?: boolean
  shift?: boolean
}

/** Structural subset of `KeyboardEvent` that shortcut matching reads. */
export interface ShortcutEventLike {
  key: string
  code?: string
  ctrlKey: boolean
  metaKey: boolean
  altKey: boolean
  shiftKey: boolean
}

export type ShortcutCategory =
  | 'Navigation & search'
  | 'Workspace windows'
  | 'Graph'
  | 'Timeline'
  | 'Settings'
  | 'Chat & assistant'
  | 'File operations'

export interface ShortcutDefinition {
  spec: ShortcutSpec
  description: string
  category: ShortcutCategory
}

/**
 * Exact-match a keyboard event against a shortcut spec.
 *
 * Every modifier must match exactly: an unspecified modifier in the
 * spec means the modifier must NOT be pressed. This matters for
 * Chrome safety — e.g. Ctrl+Shift+J (DevTools console) must not fire
 * a Ctrl+J-style handler, and Ctrl+Shift+B (bookmarks bar) must not
 * fire the Ctrl+B panel toggle. The platform modifier is Ctrl on
 * Windows/Linux and Cmd on macOS; the other platform's modifier must
 * be absent.
 *
 * @param event - The keyboard event (or a structural stand-in in tests).
 * @param spec - The shortcut combination to test.
 * @param mac - True on macOS (Cmd is the platform modifier).
 * @returns True when the event is exactly the spec's combination.
 */
export function matchesShortcut(
  event: ShortcutEventLike,
  spec: ShortcutSpec,
  mac: boolean
): boolean {
  if (spec.code !== undefined) {
    if (event.code !== spec.code) return false
  } else if (spec.key !== undefined) {
    if (event.key.toLowerCase() !== spec.key.toLowerCase()) return false
  } else {
    return false
  }

  const platformModPressed = mac ? event.metaKey : event.ctrlKey
  const otherModPressed = mac ? event.ctrlKey : event.metaKey
  if (otherModPressed) return false
  if (platformModPressed !== (spec.ctrlOrCmd ?? false)) return false
  if (event.altKey !== (spec.alt ?? false)) return false
  if (event.shiftKey !== (spec.shift ?? false)) return false
  return true
}

const KEY_LABELS: Record<string, string> = {
  escape: 'Escape',
  ' ': 'Space',
  arrowleft: '←',
  arrowright: '→',
  arrowup: '↑',
  arrowdown: '↓',
  pageup: 'PgUp',
  pagedown: 'PgDn',
  home: 'Home',
  end: 'End',
  tab: 'Tab'
}

function specKeyLabel(spec: ShortcutSpec): string {
  if (spec.code !== undefined) {
    const digit = /^Digit(\d)$/.exec(spec.code)
    if (digit) return digit[1]
    return spec.code
  }
  const key = spec.key ?? ''
  return KEY_LABELS[key.toLowerCase()] ?? (key.length === 1 ? key.toUpperCase() : key)
}

/**
 * Render a spec as a human-readable combo, e.g. `Ctrl+Shift+K`,
 * `⌘+K`, `Alt+Shift+1`, or `` Ctrl+` ``.
 *
 * @param spec - The shortcut combination to render.
 * @param mac - True on macOS (renders ⌘ instead of Ctrl).
 * @returns The display label.
 */
export function formatShortcut(spec: ShortcutSpec, mac: boolean): string {
  const parts: string[] = []
  if (spec.ctrlOrCmd) parts.push(mac ? '⌘' : 'Ctrl')
  if (spec.alt) parts.push('Alt')
  if (spec.shift) parts.push('Shift')
  parts.push(specKeyLabel(spec))
  return parts.join('+')
}

/**
 * Every global shortcut in Flowsint. Insertion order is the display
 * order within each Settings category.
 */
export const SHORTCUTS = {
  commandPalette: {
    spec: { key: 'k', ctrlOrCmd: true },
    description: 'Open command palette (navigation, panels, windows)',
    category: 'Navigation & search'
  },
  globalSearch: {
    spec: { key: 'k', ctrlOrCmd: true, shift: true },
    description: 'Search entities across investigations',
    category: 'Navigation & search'
  },
  contextPanel: {
    spec: { key: 'b', ctrlOrCmd: true },
    description: 'Toggle context panel (Entities panel in a sketch)',
    category: 'Navigation & search'
  },
  notesPanel: {
    spec: { key: 'l', ctrlOrCmd: true, shift: true },
    description: 'Toggle Notes panel',
    category: 'Navigation & search'
  },
  consolePanel: {
    spec: { key: '`', ctrlOrCmd: true },
    description: 'Toggle Console panel',
    category: 'Navigation & search'
  },
  presetInvestigate: {
    spec: { code: 'Digit1', alt: true, shift: true },
    description: 'Apply workspace preset: Investigate',
    category: 'Workspace windows'
  },
  presetReview: {
    spec: { code: 'Digit2', alt: true, shift: true },
    description: 'Apply workspace preset: Review',
    category: 'Workspace windows'
  },
  presetTimeline: {
    spec: { code: 'Digit3', alt: true, shift: true },
    description: 'Apply workspace preset: Timeline',
    category: 'Workspace windows'
  },
  presetDossier: {
    spec: { code: 'Digit4', alt: true, shift: true },
    description: 'Apply workspace preset: Dossier',
    category: 'Workspace windows'
  },
  presetAutomate: {
    spec: { code: 'Digit5', alt: true, shift: true },
    description: 'Apply workspace preset: Automate',
    category: 'Workspace windows'
  },
  panelEntities: {
    spec: { key: 'e', alt: true, shift: true },
    description: 'Show/hide Entities panel',
    category: 'Workspace windows'
  },
  panelReview: {
    spec: { key: 'r', alt: true, shift: true },
    description: 'Show/hide Review panel',
    category: 'Workspace windows'
  },
  panelActivity: {
    spec: { key: 'a', alt: true, shift: true },
    description: 'Show/hide Activity panel',
    category: 'Workspace windows'
  },
  panelDetails: {
    spec: { key: 'd', alt: true, shift: true },
    description: 'Show/hide Details panel',
    category: 'Workspace windows'
  },
  panelTimeline: {
    spec: { key: 't', alt: true, shift: true },
    description: 'Show/hide Timeline panel',
    category: 'Workspace windows'
  },
  panelNotes: {
    spec: { key: 'n', alt: true, shift: true },
    description: 'Show/hide Notes panel',
    category: 'Workspace windows'
  },
  panelChat: {
    spec: { key: 'c', alt: true, shift: true },
    description: 'Show/hide Assistant panel',
    category: 'Workspace windows'
  },
  groupLeft: {
    spec: { key: 'ArrowLeft', ctrlOrCmd: true, shift: true },
    description: 'Show/hide left panel group',
    category: 'Workspace windows'
  },
  groupRight: {
    spec: { key: 'ArrowRight', ctrlOrCmd: true, shift: true },
    description: 'Show/hide right panel group',
    category: 'Workspace windows'
  },
  groupBottom: {
    spec: { key: 'ArrowDown', ctrlOrCmd: true, shift: true },
    description: 'Show/hide bottom panel group',
    category: 'Workspace windows'
  },
  selectAllNodes: {
    spec: { key: 'a', ctrlOrCmd: true },
    description: 'Select all nodes (graph; text fields keep native select-all)',
    category: 'Graph'
  },
  focusNode: {
    spec: { key: 'f' },
    description: 'Focus current/selected node (graph)',
    category: 'Graph'
  },
  exitFocus: {
    spec: { key: 'escape' },
    description: 'Exit node focus (graph)',
    category: 'Graph'
  },
  undo: {
    spec: { key: 'z', ctrlOrCmd: true },
    description: 'Undo graph edit',
    category: 'Graph'
  },
  redo: {
    spec: { key: 'z', ctrlOrCmd: true, shift: true },
    description: 'Redo graph edit',
    category: 'Graph'
  },
  redoAlternate: {
    spec: { key: 'y', ctrlOrCmd: true },
    description: 'Redo graph edit (alternate)',
    category: 'Graph'
  },
  timelinePrevious: {
    spec: { key: '[' },
    description: 'Previous timeline event',
    category: 'Timeline'
  },
  timelineNext: {
    spec: { key: ']' },
    description: 'Next timeline event',
    category: 'Timeline'
  },
  graphSettings: {
    spec: { key: 'g', alt: true, shift: true },
    description: 'Toggle graph settings (sketch open)',
    category: 'Settings'
  },
  shortcutsHelp: {
    spec: { key: '/', ctrlOrCmd: true },
    description: 'Toggle keyboard shortcuts list (sketch open)',
    category: 'Settings'
  },
  chatToggle: {
    spec: { key: 'e', ctrlOrCmd: true, shift: true },
    description: 'Toggle chat assistant',
    category: 'Chat & assistant'
  },
  chatClose: {
    spec: { key: 'escape' },
    description: 'Close chat assistant',
    category: 'Chat & assistant'
  },
  save: {
    spec: { key: 's', ctrlOrCmd: true, shift: true },
    description: 'Save (Analysis / Flow / Template / Custom type)',
    category: 'File operations'
  }
} as const satisfies Record<string, ShortcutDefinition>

export type ShortcutId = keyof typeof SHORTCUTS

/**
 * Display label for a registered shortcut, e.g. `Ctrl+K` / `⌘+K`.
 *
 * @param id - Registry id of the shortcut.
 * @param mac - True on macOS.
 * @returns The display label.
 */
export function shortcutLabel(id: ShortcutId, mac: boolean): string {
  return formatShortcut(SHORTCUTS[id].spec, mac)
}

/** Ctrl/Cmd combos Chrome reserves for browser functions (exact combos). */
const CHROME_RESERVED_MOD_KEYS = new Set([
  't', // new tab
  'n', // new window
  'w', // close tab
  'p', // print
  'j', // downloads
  'd', // bookmark
  's', // save page
  'f', // find
  'l', // address bar
  'g', // find next
  'e' // omnibox search
])

/** Ctrl/Cmd+Shift combos Chrome reserves for browser functions (exact combos). */
const CHROME_RESERVED_MOD_SHIFT_KEYS = new Set([
  't', // reopen closed tab
  'n', // incognito window
  'w', // close window
  'j', // DevTools console
  'i', // DevTools
  'c', // inspect element
  'g', // find previous
  'b', // bookmarks bar
  'o', // bookmark manager
  'm' // switch user/profile
])

function specDigit(spec: ShortcutSpec): string | null {
  if (spec.code !== undefined) {
    const digit = /^Digit(\d)$/.exec(spec.code)
    return digit ? digit[1] : null
  }
  return spec.key !== undefined && /^\d$/.test(spec.key) ? spec.key : null
}

/**
 * Whether a spec collides with a Chrome-reserved shortcut under the
 * policy in this file's header. Used by tests to keep the registry
 * conflict-free; not a runtime gate.
 *
 * @param spec - The combination to check.
 * @returns True when Chrome reserves the combination.
 */
export function isChromeReservedShortcut(spec: ShortcutSpec): boolean {
  const key = (spec.key ?? '').toLowerCase()
  const digit = specDigit(spec)

  if (key === 'f11') return true

  if (spec.ctrlOrCmd && !spec.alt) {
    if (digit !== null) return true // Ctrl/Cmd+1…9 tab switching
    if (key === 'tab' || key === 'pageup' || key === 'pagedown') return true
    if (!spec.shift && CHROME_RESERVED_MOD_KEYS.has(key)) return true
    if (spec.shift && CHROME_RESERVED_MOD_SHIFT_KEYS.has(key)) return true
  }

  // Alt+1…9 switches tabs on ChromeOS/Firefox; Alt+Home is Chrome's home page.
  if (spec.alt && !spec.ctrlOrCmd && !spec.shift) {
    if (digit !== null) return true
    if (key === 'home') return true
  }

  return false
}
