import * as React from 'react'
import { useNavigate } from '@tanstack/react-router'
import { useQuery } from '@tanstack/react-query'
import { Search } from 'lucide-react'
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList
} from '@/components/ui/command'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle
} from '@/components/ui/dialog'
import { useKeyboardShortcut } from '@/hooks/use-keyboard-shortcut'
import { SHORTCUTS } from '@/lib/keyboard-shortcuts'
import { useIcon } from '@/hooks/use-icon'
import { searchService, type SearchResultNode } from '@/api/search-service'

/**
 * Ctrl+Shift+K quick-open: entity search across every investigation
 * the user can read. Selecting a result opens its sketch and focuses
 * the node via the ?focus= deep link. (Remapped from Ctrl+P, which is
 * Chrome's print shortcut.)
 */

function ResultIcon({ type }: { type: string }) {
  const Icon = useIcon(type)
  return <Icon className="size-4 shrink-0 text-muted-foreground" />
}

export function openGlobalSearch(): void {
  window.dispatchEvent(new CustomEvent('flowsint:open-global-search'))
}

export function GlobalSearch() {
  const [open, setOpen] = React.useState(false)
  const [query, setQuery] = React.useState('')
  const [debouncedQuery, setDebouncedQuery] = React.useState('')
  const navigate = useNavigate()

  useKeyboardShortcut({
    ...SHORTCUTS.globalSearch.spec,
    callback: () => setOpen((prev) => !prev)
  })

  React.useEffect(() => {
    const handler = () => setOpen(true)
    window.addEventListener('flowsint:open-global-search', handler)
    return () => window.removeEventListener('flowsint:open-global-search', handler)
  }, [])

  React.useEffect(() => {
    const timer = setTimeout(() => setDebouncedQuery(query.trim()), 200)
    return () => clearTimeout(timer)
  }, [query])

  const { data, isFetching } = useQuery({
    queryKey: ['global-search', debouncedQuery],
    queryFn: () => searchService.search(debouncedQuery),
    enabled: open && debouncedQuery.length >= 2,
    staleTime: 10_000
  })

  const openResult = React.useCallback(
    (investigationId: string, sketchId: string, node: SearchResultNode) => {
      setOpen(false)
      navigate({
        to: '/dashboard/investigations/$investigationId/$type/$id',
        params: { investigationId, type: 'graph', id: sketchId },
        search: { focus: node.node_uuid ?? node.element_id ?? '' }
      })
    },
    [navigate]
  )

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogHeader className="sr-only">
        <DialogTitle>Search entities</DialogTitle>
        <DialogDescription>
          Search entities across all investigations
        </DialogDescription>
      </DialogHeader>
      <DialogContent className="overflow-hidden p-0">
        <Command
          shouldFilter={false}
          className="[&_[cmdk-group-heading]]:text-muted-foreground **:data-[slot=command-input-wrapper]:h-12 [&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:font-medium [&_[cmdk-group]]:px-2 [&_[cmdk-group]:not([hidden])_~[cmdk-group]]:pt-0 [&_[cmdk-input-wrapper]_svg]:h-5 [&_[cmdk-input-wrapper]_svg]:w-5 [&_[cmdk-input]]:h-12 [&_[cmdk-item]]:px-2 [&_[cmdk-item]]:py-3 [&_[cmdk-item]_svg]:h-5 [&_[cmdk-item]_svg]:w-5"
        >
      <CommandInput
        placeholder="Search entities across investigations…"
        value={query}
        onValueChange={setQuery}
      />
      <CommandList>
        {debouncedQuery.length < 2 && (
          <div className="py-6 text-center text-sm text-muted-foreground">
            Type at least 2 characters — name, phone, email, or address.
          </div>
        )}
        {debouncedQuery.length >= 2 && !isFetching && (data?.total ?? 0) === 0 && (
          <CommandEmpty>No entities match “{debouncedQuery}”.</CommandEmpty>
        )}
        {isFetching && debouncedQuery.length >= 2 && (
          <div className="py-6 text-center text-sm text-muted-foreground">
            Searching…
          </div>
        )}
        {data?.groups.map((group) => (
          <CommandGroup
            key={group.sketch_id}
            heading={`${group.investigation_title} · ${group.sketch_title}`}
          >
            {group.results.map((node) => (
              <CommandItem
                key={`${group.sketch_id}-${node.node_uuid ?? node.element_id}`}
                value={`${group.sketch_id}:${node.node_uuid ?? node.element_id}`}
                onSelect={() =>
                  openResult(group.investigation_id, group.sketch_id, node)
                }
              >
                <ResultIcon type={node.type ?? 'unknown'} />
                <div className="flex flex-col min-w-0">
                  <span className="truncate">{node.label ?? node.element_id}</span>
                  <span className="text-xs text-muted-foreground truncate">
                    {node.type}
                    {node.snippet ? ` · ${node.snippet}` : ''}
                  </span>
                </div>
              </CommandItem>
            ))}
          </CommandGroup>
        ))}
        {data?.truncated && (
          <div className="py-2 text-center text-xs text-muted-foreground">
            <Search className="inline size-3 mr-1" />
            More results exist — refine the search.
          </div>
        )}
      </CommandList>
        </Command>
      </DialogContent>
    </Dialog>
  )
}
