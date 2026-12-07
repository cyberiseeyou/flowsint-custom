import { createFileRoute } from '@tanstack/react-router'
import { PageLayout } from '@/components/layout/page-layout'
import { KeyboardShortcutsContent } from '@/components/sketches/settings/settings'

export const Route = createFileRoute('/_auth/dashboard/settings/shortcuts')({
  component: ShortcutsSettingsPage
})

function ShortcutsSettingsPage() {
  return (
    <PageLayout
      title="Keyboard Shortcuts"
      description="Every keyboard shortcut in Flowsint. The same list is available in-sketch with Ctrl+K."
    >
      <div className="max-w-2xl">
        <KeyboardShortcutsContent />
      </div>
    </PageLayout>
  )
}
