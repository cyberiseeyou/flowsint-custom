import { createFileRoute, useNavigate } from '@tanstack/react-router'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { PageLayout } from '@/components/layout/page-layout'
import { RegistryBrowser } from '@/components/enrichers/registry-browser'
import { EnricherDetailSheet } from '@/components/enrichers/enricher-detail-sheet'
import { TemplatesTabContent } from '@/components/enrichers/templates-page'

interface EnrichersSearch {
  enricher?: string
  tab?: 'registry' | 'templates'
}

export const Route = createFileRoute('/_auth/dashboard/enrichers/')({
  validateSearch: (search: Record<string, unknown>): EnrichersSearch => ({
    enricher: typeof search.enricher === 'string' ? search.enricher : undefined,
    tab: search.tab === 'templates' ? 'templates' : 'registry'
  }),
  component: EnrichersPage
})

/**
 * Top-level Enrichers page: the registry browser is the primary
 * surface; YAML template management remains available as a tab
 * until Settings consolidation re-homes it.
 */
function EnrichersPage() {
  const navigate = useNavigate()
  const { enricher, tab } = Route.useSearch()
  const activeTab = enricher ? 'registry' : (tab ?? 'registry')

  const setSearch = (patch: Partial<EnrichersSearch>) => {
    navigate({
      to: '/dashboard/enrichers',
      search: (prev: EnrichersSearch) => ({ ...prev, ...patch }),
      replace: true
    })
  }

  return (
    <PageLayout
      title="Enrichers"
      description="Browse every enricher: what it takes in, what it produces, whether it touches the target, which keys it needs, and how it has performed."
    >
      <Tabs
        value={activeTab}
        onValueChange={(value) =>
          setSearch({ tab: value as 'registry' | 'templates', enricher: undefined })
        }
        className="space-y-6"
      >
        <TabsList>
          <TabsTrigger value="registry">Registry</TabsTrigger>
          <TabsTrigger value="templates">Templates</TabsTrigger>
        </TabsList>

        <TabsContent value="registry" className="mt-0">
          <RegistryBrowser
            onSelectEnricher={(name) => setSearch({ enricher: name, tab: 'registry' })}
          />
        </TabsContent>

        <TabsContent value="templates" className="mt-0">
          <TemplatesTabContent />
        </TabsContent>
      </Tabs>

      <EnricherDetailSheet
        enricherName={enricher ?? null}
        onClose={() => setSearch({ enricher: undefined })}
      />
    </PageLayout>
  )
}
