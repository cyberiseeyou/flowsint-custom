import { useLayoutStore } from '@/stores/layout-store'
import { useWorkspaceStore } from '@/stores/workspace-store'
import { Bot, X } from 'lucide-react'
import { Button } from '../ui/button'
import { Card } from '../ui/card'
import { ResizableChat } from './resizable-chat'
import { ChatPanelContent } from './chat-panel-content'
import { toggleChatPanel } from '@/components/sketches/workspace/workspace-actions'
import { useKeyboardShortcut } from '@/hooks/use-keyboard-shortcut'
import { isMac } from '@/lib/utils'
import { SHORTCUTS, shortcutLabel } from '@/lib/keyboard-shortcuts'

/**
 * Floating chat host for non-graph routes. On the sketch workspace
 * the chat lives in a dockable panel; here only the launcher button
 * remains and toggles that panel.
 */
const FloatingChat = () => {
  const isOpenChat = useLayoutStore((s) => s.isOpenChat)
  const toggleChat = useLayoutStore((s) => s.toggleChat)
  const closeChat = useLayoutStore((s) => s.closeChat)
  const dockActive = useWorkspaceStore((s) => s.dockActive)

  const handleToggle = () => {
    if (dockActive) {
      toggleChatPanel()
    } else {
      toggleChat()
    }
  }

  const handleClose = () => {
    if (dockActive) {
      // Close-only: Escape must never open the panel (toggleChatPanel
      // toggles, and isOpenChat mirrors the dock chat panel's state).
      if (isOpenChat) toggleChatPanel()
    } else {
      closeChat()
    }
  }

  useKeyboardShortcut({ ...SHORTCUTS.chatToggle.spec, callback: handleToggle })
  useKeyboardShortcut({ ...SHORTCUTS.chatClose.spec, callback: handleClose })

  return (
    <>
      {!dockActive && isOpenChat && (
        <div className="fixed bottom-12 right-4 z-50">
          <ResizableChat>
            <Card className="h-full w-full flex flex-col py-0">
              <ChatPanelContent onClose={handleClose} />
            </Card>
          </ResizableChat>
        </div>
      )}
      <div className="fixed bottom-12 right-4 z-50">
        <Button
          onClick={handleToggle}
          className="h-12 w-12 rounded-full shadow-lg"
          size="icon"
          title={`Assistant (${shortcutLabel('chatToggle', isMac)})`}
        >
          {isOpenChat ? <X className="h-6 w-6" /> : <Bot className="h-6 w-6" />}
        </Button>
      </div>
    </>
  )
}

export default FloatingChat
