import { createFileRoute } from '@tanstack/react-router'
import { PageLayout } from '@/components/layout/page-layout'
import { ModeToggle } from '@/components/mode-toggle'
import { GraphDisplaySettings } from '@/components/sketches/settings/settings'
import { isMac } from '@/lib/utils'
import { shortcutLabel } from '@/lib/keyboard-shortcuts'

export const Route = createFileRoute('/_auth/dashboard/settings/display')({
  component: DisplaySettingsPage
})

function DisplaySettingsPage() {
  return (
    <PageLayout
      title="Display"
      description="Theme and graph appearance. Changes apply immediately and are saved per user."
    >
      <div className="flex max-w-3xl flex-col gap-8">
        <section className="flex items-center justify-between rounded-md border p-4">
          <div className="space-y-1">
            <h2 className="text-sm font-semibold text-foreground">Theme</h2>
            <p className="text-sm text-muted-foreground">Light, dark, or follow your system.</p>
          </div>
          <ModeToggle />
        </section>
        <section className="space-y-3">
          <div className="space-y-1">
            <h2 className="text-sm font-semibold text-foreground">Graph appearance</h2>
            <p className="text-sm text-muted-foreground">
              The same controls as the in-sketch graph settings (
              {shortcutLabel('graphSettings', isMac)} while a sketch is open).
            </p>
          </div>
          <GraphDisplaySettings />
        </section>
      </div>
    </PageLayout>
  )
}
