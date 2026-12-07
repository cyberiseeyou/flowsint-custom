import { createFileRoute } from '@tanstack/react-router'
import { PageLayout } from '@/components/layout/page-layout'
import { KeyboardShortcutsContent } from '@/components/sketches/settings/settings'
import { isMac } from '@/lib/utils'
import { shortcutLabel } from '@/lib/keyboard-shortcuts'

export const Route = createFileRoute('/_auth/dashboard/settings/shortcuts')({
  component: ShortcutsSettingsPage
})

function ShortcutsSettingsPage() {
  return (
    <PageLayout
      title="Keyboard Shortcuts"
      description={`Every keyboard shortcut in Flowsint. The same list is available in-sketch with ${shortcutLabel('shortcutsHelp', isMac)}.`}
    >
      <div className="max-w-2xl">
        <KeyboardShortcutsContent />
      </div>
    </PageLayout>
  )
}
