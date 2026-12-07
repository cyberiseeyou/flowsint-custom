import { describe, it, expect } from 'vitest'
import {
  SHORTCUTS,
  formatShortcut,
  isChromeReservedShortcut,
  matchesShortcut,
  shortcutLabel,
  type ShortcutEventLike,
  type ShortcutId
} from './keyboard-shortcuts'

/**
 * Shortcut matching and the Chrome-conflict policy (audit 2026-12-07):
 * every registered combo must be free of Chrome-reserved shortcuts,
 * matching is exact (extra modifiers never fire a handler), and the
 * pre-remap combos (Ctrl+J/P/D/L/S/G/E, Alt+1…5) must stay dead.
 */

function keyEvent(partial: Partial<ShortcutEventLike>): ShortcutEventLike {
  return {
    key: '',
    code: '',
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    shiftKey: false,
    ...partial
  }
}

const WIN = false
const MAC = true

describe('registry Chrome-conflict policy', () => {
  it('assigns no Chrome-reserved combination', () => {
    for (const [id, definition] of Object.entries(SHORTCUTS)) {
      expect(
        isChromeReservedShortcut(definition.spec),
        `${id} (${formatShortcut(definition.spec, WIN)}) must not be Chrome-reserved`
      ).toBe(false)
    }
  })

  it('assigns no duplicate combination', () => {
    const seen = new Map<string, ShortcutId>()
    for (const [id, definition] of Object.entries(SHORTCUTS)) {
      const signature = formatShortcut(definition.spec, WIN)
      const duplicate = seen.get(signature)
      // Escape is intentionally shared: graph focus-exit and chat-close
      // are both plain Escape, disambiguated by their handlers' guards.
      const sharedEscape =
        signature === 'Escape' &&
        ((duplicate === 'exitFocus' && id === 'chatClose') ||
          (duplicate === 'chatClose' && id === 'exitFocus'))
      expect(duplicate === undefined || sharedEscape, `${id} duplicates ${duplicate}`).toBe(true)
      seen.set(signature, id as ShortcutId)
    }
  })

  it('flags the reserved combos the remap moved away from', () => {
    expect(isChromeReservedShortcut({ key: 'j', ctrlOrCmd: true })).toBe(true) // downloads
    expect(isChromeReservedShortcut({ key: 'p', ctrlOrCmd: true })).toBe(true) // print
    expect(isChromeReservedShortcut({ key: 'd', ctrlOrCmd: true })).toBe(true) // bookmark
    expect(isChromeReservedShortcut({ key: 'l', ctrlOrCmd: true })).toBe(true) // address bar
    expect(isChromeReservedShortcut({ key: 's', ctrlOrCmd: true })).toBe(true) // save page
    expect(isChromeReservedShortcut({ key: 'g', ctrlOrCmd: true })).toBe(true) // find next
    expect(isChromeReservedShortcut({ key: 'g', ctrlOrCmd: true, shift: true })).toBe(true) // find previous
    expect(isChromeReservedShortcut({ key: 'e', ctrlOrCmd: true })).toBe(true) // omnibox search
    expect(isChromeReservedShortcut({ key: 't', ctrlOrCmd: true })).toBe(true) // new tab
    expect(isChromeReservedShortcut({ key: 't', ctrlOrCmd: true, shift: true })).toBe(true) // reopen tab
    expect(isChromeReservedShortcut({ key: 'j', ctrlOrCmd: true, shift: true })).toBe(true) // DevTools console
    expect(isChromeReservedShortcut({ key: 'b', ctrlOrCmd: true, shift: true })).toBe(true) // bookmarks bar
    expect(isChromeReservedShortcut({ code: 'Digit1', ctrlOrCmd: true })).toBe(true) // tab switching
    expect(isChromeReservedShortcut({ code: 'Digit1', alt: true })).toBe(true) // ChromeOS tab switching
  })
})

describe('matchesShortcut', () => {
  it('fires the palette on Ctrl+K and not on the old Ctrl+J', () => {
    const palette = SHORTCUTS.commandPalette.spec
    expect(matchesShortcut(keyEvent({ key: 'k', ctrlKey: true }), palette, WIN)).toBe(true)
    expect(matchesShortcut(keyEvent({ key: 'j', ctrlKey: true }), palette, WIN)).toBe(false)
  })

  it('uses Cmd as the platform modifier on macOS', () => {
    const palette = SHORTCUTS.commandPalette.spec
    expect(matchesShortcut(keyEvent({ key: 'k', metaKey: true }), palette, MAC)).toBe(true)
    expect(matchesShortcut(keyEvent({ key: 'k', ctrlKey: true }), palette, MAC)).toBe(false)
    expect(matchesShortcut(keyEvent({ key: 'k', metaKey: true }), palette, WIN)).toBe(false)
  })

  it('requires exact modifiers so richer Chrome combos pass through', () => {
    const palette = SHORTCUTS.commandPalette.spec
    // Ctrl+Shift+K is entity search, not the palette.
    expect(
      matchesShortcut(keyEvent({ key: 'K', ctrlKey: true, shiftKey: true }), palette, WIN)
    ).toBe(false)
    expect(
      matchesShortcut(
        keyEvent({ key: 'K', ctrlKey: true, shiftKey: true }),
        SHORTCUTS.globalSearch.spec,
        WIN
      )
    ).toBe(true)
    // Ctrl+Shift+B (bookmarks bar) must not fire the Ctrl+B panel toggle.
    expect(
      matchesShortcut(
        keyEvent({ key: 'B', ctrlKey: true, shiftKey: true }),
        SHORTCUTS.contextPanel.spec,
        WIN
      )
    ).toBe(false)
    expect(
      matchesShortcut(keyEvent({ key: 'b', ctrlKey: true }), SHORTCUTS.contextPanel.spec, WIN)
    ).toBe(true)
    // Ctrl+Alt+K fires nothing.
    expect(
      matchesShortcut(keyEvent({ key: 'k', ctrlKey: true, altKey: true }), palette, WIN)
    ).toBe(false)
  })

  it('matches shifted letters case-insensitively', () => {
    expect(
      matchesShortcut(
        keyEvent({ key: 'S', ctrlKey: true, shiftKey: true }),
        SHORTCUTS.save.spec,
        WIN
      )
    ).toBe(true)
    // Plain Ctrl+S (Chrome save-page) no longer saves in-app.
    expect(matchesShortcut(keyEvent({ key: 's', ctrlKey: true }), SHORTCUTS.save.spec, WIN)).toBe(
      false
    )
  })

  it('matches workspace presets by code so Shift symbols do not break them', () => {
    const preset = SHORTCUTS.presetInvestigate.spec
    // US layout: Alt+Shift+1 reports key '!' with code 'Digit1'.
    expect(
      matchesShortcut(
        keyEvent({ key: '!', code: 'Digit1', altKey: true, shiftKey: true }),
        preset,
        WIN
      )
    ).toBe(true)
    // Old Alt+1 (ChromeOS/Firefox tab switch) is dead.
    expect(
      matchesShortcut(keyEvent({ key: '1', code: 'Digit1', altKey: true }), preset, WIN)
    ).toBe(false)
    // Ctrl+Alt+Shift+1 is not the preset either.
    expect(
      matchesShortcut(
        keyEvent({ key: '!', code: 'Digit1', altKey: true, shiftKey: true, ctrlKey: true }),
        preset,
        WIN
      )
    ).toBe(false)
  })

  it('matches the remapped console, notes, chat, settings, and help combos', () => {
    expect(
      matchesShortcut(keyEvent({ key: '`', ctrlKey: true }), SHORTCUTS.consolePanel.spec, WIN)
    ).toBe(true)
    expect(
      matchesShortcut(keyEvent({ key: 'd', ctrlKey: true }), SHORTCUTS.consolePanel.spec, WIN)
    ).toBe(false)
    expect(
      matchesShortcut(
        keyEvent({ key: 'L', ctrlKey: true, shiftKey: true }),
        SHORTCUTS.notesPanel.spec,
        WIN
      )
    ).toBe(true)
    expect(
      matchesShortcut(keyEvent({ key: 'l', ctrlKey: true }), SHORTCUTS.notesPanel.spec, WIN)
    ).toBe(false)
    expect(
      matchesShortcut(
        keyEvent({ key: 'E', ctrlKey: true, shiftKey: true }),
        SHORTCUTS.chatToggle.spec,
        WIN
      )
    ).toBe(true)
    expect(
      matchesShortcut(
        keyEvent({ key: 'G', altKey: true, shiftKey: true }),
        SHORTCUTS.graphSettings.spec,
        WIN
      )
    ).toBe(true)
    expect(
      matchesShortcut(keyEvent({ key: '/', ctrlKey: true }), SHORTCUTS.shortcutsHelp.spec, WIN)
    ).toBe(true)
    // Ctrl+K now opens the palette; it must not also toggle the shortcuts list.
    expect(
      matchesShortcut(keyEvent({ key: 'k', ctrlKey: true }), SHORTCUTS.shortcutsHelp.spec, WIN)
    ).toBe(false)
  })

  it('matches dock-group toggles on Ctrl/Cmd+Shift+Arrow only', () => {
    expect(
      matchesShortcut(
        keyEvent({ key: 'ArrowLeft', ctrlKey: true, shiftKey: true }),
        SHORTCUTS.groupLeft.spec,
        WIN
      )
    ).toBe(true)
    expect(
      matchesShortcut(
        keyEvent({ key: 'ArrowRight', metaKey: true, shiftKey: true }),
        SHORTCUTS.groupRight.spec,
        MAC
      )
    ).toBe(true)
    expect(
      matchesShortcut(
        keyEvent({ key: 'ArrowDown', ctrlKey: true, shiftKey: true }),
        SHORTCUTS.groupBottom.spec,
        WIN
      )
    ).toBe(true)
    // Plain arrows (briefing/triage stepping) and Ctrl+Arrow never fire them.
    expect(
      matchesShortcut(keyEvent({ key: 'ArrowLeft' }), SHORTCUTS.groupLeft.spec, WIN)
    ).toBe(false)
    expect(
      matchesShortcut(
        keyEvent({ key: 'ArrowLeft', ctrlKey: true }),
        SHORTCUTS.groupLeft.spec,
        WIN
      )
    ).toBe(false)
    expect(shortcutLabel('groupLeft', WIN)).toBe('Ctrl+Shift+←')
    expect(shortcutLabel('groupBottom', MAC)).toBe('⌘+Shift+↓')
  })

  it('keeps plain scoped keys modifier-free', () => {
    expect(matchesShortcut(keyEvent({ key: 'f' }), SHORTCUTS.focusNode.spec, WIN)).toBe(true)
    expect(
      matchesShortcut(keyEvent({ key: 'f', ctrlKey: true }), SHORTCUTS.focusNode.spec, WIN)
    ).toBe(false)
    expect(matchesShortcut(keyEvent({ key: 'Escape' }), SHORTCUTS.exitFocus.spec, WIN)).toBe(
      true
    )
    expect(
      matchesShortcut(keyEvent({ key: 'Escape', ctrlKey: true }), SHORTCUTS.exitFocus.spec, WIN)
    ).toBe(false)
    expect(matchesShortcut(keyEvent({ key: '[' }), SHORTCUTS.timelinePrevious.spec, WIN)).toBe(
      true
    )
  })

  it('keeps undo/redo editing combos distinct', () => {
    expect(matchesShortcut(keyEvent({ key: 'z', ctrlKey: true }), SHORTCUTS.undo.spec, WIN)).toBe(
      true
    )
    expect(
      matchesShortcut(keyEvent({ key: 'Z', ctrlKey: true, shiftKey: true }), SHORTCUTS.undo.spec, WIN)
    ).toBe(false)
    expect(
      matchesShortcut(keyEvent({ key: 'Z', ctrlKey: true, shiftKey: true }), SHORTCUTS.redo.spec, WIN)
    ).toBe(true)
    expect(
      matchesShortcut(keyEvent({ key: 'y', ctrlKey: true }), SHORTCUTS.redoAlternate.spec, WIN)
    ).toBe(true)
  })
})

describe('shortcut labels', () => {
  it('renders platform-appropriate combos', () => {
    expect(shortcutLabel('commandPalette', WIN)).toBe('Ctrl+K')
    expect(shortcutLabel('commandPalette', MAC)).toBe('⌘+K')
    expect(shortcutLabel('globalSearch', WIN)).toBe('Ctrl+Shift+K')
    expect(shortcutLabel('consolePanel', WIN)).toBe('Ctrl+`')
    expect(shortcutLabel('presetInvestigate', WIN)).toBe('Alt+Shift+1')
    expect(shortcutLabel('presetAutomate', WIN)).toBe('Alt+Shift+5')
    expect(shortcutLabel('panelEntities', WIN)).toBe('Alt+Shift+E')
    expect(shortcutLabel('shortcutsHelp', WIN)).toBe('Ctrl+/')
    expect(shortcutLabel('save', WIN)).toBe('Ctrl+Shift+S')
    expect(shortcutLabel('exitFocus', WIN)).toBe('Escape')
  })
})
