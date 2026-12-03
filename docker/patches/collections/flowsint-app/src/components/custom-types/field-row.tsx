import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue
} from '@/components/ui/select'
import { Button } from '@/components/ui/button'
import { GripVertical, Trash2, ChevronRight, Asterisk } from 'lucide-react'
import { cn } from '@/lib/utils'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { Textarea } from '@/components/ui/textarea'
import { Switch } from '@/components/ui/switch'
import { useState } from 'react'
import { Reorder, useDragControls } from 'framer-motion'

export interface SchemaField {
  id: string
  key: string
  title: string
  type: string
  format?: string
  description?: string
  required: boolean
  /** Canonical semantic meaning (custom_type_projection vocabulary). */
  semantic?: string
}

/**
 * Canonical semantic meanings a custom field can declare. Mirrors
 * the backend vocabulary in custom_type_projection.CANONICAL_MEANINGS;
 * mapped fields feed enricher projection, verification-gate
 * anchors, merge candidates, and search.
 */
export const SEMANTIC_MEANINGS = [
  { value: 'person_name', label: 'Person name', hint: 'Full name of a person — drives name matching, merge candidates, and gate name agreement' },
  { value: 'birth_date', label: 'Birth date', hint: 'Date of birth (YYYY-MM-DD; partial OK) — a strong verification anchor' },
  { value: 'birth_year', label: 'Birth year', hint: 'Year of birth only — a strong verification anchor' },
  { value: 'phone', label: 'Phone number', hint: 'Full or masked phone — masked values are kept as partial identifiers' },
  { value: 'email', label: 'Email address', hint: 'Full or masked email — masked values are kept as partial identifiers' },
  { value: 'street_address', label: 'Street address', hint: 'Street line — with city/state/ZIP it becomes a strong verification anchor' },
  { value: 'city', label: 'City', hint: 'City of an address or residence' },
  { value: 'state', label: 'State / region', hint: 'State or region of an address or residence' },
  { value: 'zip', label: 'ZIP / postal code', hint: 'ZIP or postal code of an address' },
  { value: 'username', label: 'Username / handle', hint: 'Online username for account discovery' },
  { value: 'url', label: 'URL', hint: 'Web URL (profile, photo, or page link)' },
  { value: 'date', label: 'Date', hint: 'A generic date associated with this entity' },
  { value: 'free_text', label: 'Free text', hint: 'Plain text — searchable, never used as a verification anchor' }
] as const

export function semanticLabel(value?: string): string | undefined {
  return SEMANTIC_MEANINGS.find((m) => m.value === value)?.label
}

const FIELD_TYPES = [
  { value: 'string', label: 'Text' },
  { value: 'number', label: 'Number' },
  { value: 'integer', label: 'Integer' },
  { value: 'boolean', label: 'Boolean' },
  { value: 'array', label: 'List' },
  { value: 'object', label: 'Object' }
] as const

const FIELD_FORMATS = [
  { value: 'none', label: 'None' },
  { value: 'email', label: 'Email' },
  { value: 'uri', label: 'URL' },
  { value: 'date', label: 'Date' },
  { value: 'date-time', label: 'Date & Time' },
  { value: 'ipv4', label: 'IPv4' },
  { value: 'ipv6', label: 'IPv6' }
] as const

interface FieldRowProps {
  field: SchemaField
  onUpdate: (updates: Partial<SchemaField>) => void
  onDelete: () => void
}

export function FieldRow({ field, onUpdate, onDelete }: FieldRowProps) {
  const [expanded, setExpanded] = useState(false)
  const dragControls = useDragControls()

  return (
    <Reorder.Item
      value={field}
      dragListener={false}
      dragControls={dragControls}
      className="list-none"
      // whileDrag={{ scsale: 1.01, boxShadow: '0 4px 16px rgba(0,0,0,0.08)', zIndex: 50 }}
      transition={{ duration: 0.15 }}
    >
      <Collapsible open={expanded} onOpenChange={setExpanded}>
        <div
          className={cn(
            'group rounded-lg border bg-background relative',
            field.required && 'border-primary/20 bg-primary/3'
          )}
        >
          {field.required && (
            <div className="absolute -top-2 -left-2 rounded-full border border-primary/50 bg-card">
              <Asterisk className="h-4 w-4 text-primary" />
            </div>
          )}
          <div className="flex items-center gap-2 px-2 py-1.5">
            <div className="flex items-center gap-1 shrink-0">
              <button
                className="touch-none p-0.5 rounded hover:bg-muted transition-colors cursor-grab active:cursor-grabbing"
                onPointerDown={(e) => dragControls.start(e)}
              >
                <GripVertical className="h-3.5 w-3.5 text-muted-foreground/40 group-hover:text-muted-foreground/70 transition-colors" />
              </button>
              <CollapsibleTrigger asChild>
                <button className="p-1 rounded hover:bg-muted transition-colors">
                  <ChevronRight
                    className={cn(
                      'h-3.5 w-3.5 text-muted-foreground transition-transform',
                      expanded && 'rotate-90'
                    )}
                  />
                </button>
              </CollapsibleTrigger>
            </div>

            <div className="flex-1 grid grid-cols-[1fr_1fr_120px_120px] gap-2 items-center">
              <Input
                value={field.key}
                onChange={(e) =>
                  onUpdate({ key: e.target.value.toLowerCase().replace(/\s+/g, '_') })
                }
                placeholder="field_key"
                className="h-8 text-sm border-transparent bg-transparent hover:border-border focus:border-border focus:bg-background transition-colors"
              />
              <Input
                value={field.title}
                onChange={(e) => onUpdate({ title: e.target.value })}
                placeholder="Display name"
                className="h-8 text-sm border-transparent bg-transparent hover:border-border focus:border-border focus:bg-background transition-colors"
              />
              <Select value={field.type} onValueChange={(v: string) => onUpdate({ type: v })}>
                <SelectTrigger className="h-8 text-sm border-transparent bg-transparent hover:border-border transition-colors">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {FIELD_TYPES.map((t) => (
                    <SelectItem key={t.value} value={t.value}>
                      {t.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Select
                value={field.format || 'none'}
                onValueChange={(v: string) => onUpdate({ format: v === 'none' ? undefined : v })}
              >
                <SelectTrigger className="h-8 text-sm border-transparent bg-transparent hover:border-border transition-colors">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {FIELD_FORMATS.map((f) => (
                    <SelectItem key={f.value} value={f.value}>
                      {f.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <div className="flex items-center gap-1 shrink-0">
              {field.semantic && (
                <span
                  className="inline-flex items-center rounded-full border border-primary/30 bg-primary/5 px-2 py-0.5 text-[10px] font-medium text-primary"
                  title={`Mapped to canonical meaning: ${semanticLabel(field.semantic)}`}
                >
                  {semanticLabel(field.semantic)}
                </span>
              )}
              <Button
                variant="ghost"
                size="icon"
                className="h-7 w-7 opacity-0 group-hover:opacity-100 transition-opacity text-muted-foreground hover:text-destructive"
                onClick={onDelete}
              >
                <Trash2 className="h-3.5 w-3.5" />
              </Button>
            </div>
          </div>

          {/* Expanded details */}
          <CollapsibleContent>
            <div className="px-10 pb-3 space-y-3">
              <div className="grid grid-cols-2 gap-4">
                <div className="space-y-1.5">
                  <label className="text-xs font-medium text-muted-foreground">Description</label>
                  <Textarea
                    value={field.description || ''}
                    onChange={(e) => onUpdate({ description: e.target.value })}
                    placeholder="Describe what this field is for..."
                    rows={2}
                    className="text-sm resize-none"
                  />
                </div>
                <div className="space-y-3">
                  <div className="flex items-center justify-between">
                    <label className="text-xs font-medium text-muted-foreground">
                      Required field
                    </label>
                    <Switch
                      checked={field.required}
                      onCheckedChange={(checked: boolean) => onUpdate({ required: checked })}
                    />
                  </div>
                  <div className="space-y-1.5">
                    <label className="text-xs font-medium text-muted-foreground">
                      Meaning
                    </label>
                    <Select
                      value={field.semantic || 'none'}
                      onValueChange={(v: string) =>
                        onUpdate({ semantic: v === 'none' ? undefined : v })
                      }
                    >
                      <SelectTrigger className="h-8 text-sm">
                        <SelectValue placeholder="No meaning" />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="none">No meaning</SelectItem>
                        {SEMANTIC_MEANINGS.map((m) => (
                          <SelectItem key={m.value} value={m.value}>
                            {m.label}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                    <p className="text-[11px] leading-relaxed text-muted-foreground/70">
                      {SEMANTIC_MEANINGS.find((m) => m.value === field.semantic)?.hint ||
                        'Map this field to a canonical meaning so enrichers, the verification gate, merge candidates, and search can use it.'}
                    </p>
                  </div>
                </div>
              </div>
            </div>
          </CollapsibleContent>
        </div>
      </Collapsible>
    </Reorder.Item>
  )
}
