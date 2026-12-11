import { useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Download, ExternalLink, FileText, Maximize2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle
} from '@/components/ui/dialog'
import type { GraphNode } from '@/types'

/**
 * Document viewer for Document nodes: renders the node's
 * Markdown ``content`` as an actual readable document, with
 * a full-screen reading dialog and a Markdown download.
 * A Document node without rendered content falls back to
 * its description text so nothing is ever a dead stub.
 */
export function DocumentViewer({ node }: { node: GraphNode }) {
  const [open, setOpen] = useState(false)
  const props = node.nodeProperties ?? {}
  const content =
    typeof props.content === 'string' && props.content.trim()
      ? props.content
      : typeof props.description === 'string'
        ? props.description
        : ''
  const title = String(props.title ?? node.nodeLabel ?? 'Document')
  const docType = props.doc_type ? String(props.doc_type) : null
  const source = props.source ? String(props.source) : null
  const sourceUrl =
    typeof props.source_url === 'string' && props.source_url.startsWith('http')
      ? props.source_url
      : null
  const created = props.created_date ? String(props.created_date).slice(0, 10) : null

  const download = () => {
    const blob = new Blob([content], { type: 'text/markdown' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${title.replace(/[^A-Za-z0-9 _-]/g, '').trim() || 'document'}.md`
    a.click()
    URL.revokeObjectURL(url)
  }

  const body = (
    <div className="prose prose-sm dark:prose-invert max-w-none text-[13px] leading-relaxed [&_h1]:text-lg [&_h2]:text-base [&_h3]:text-sm [&_ul]:my-1 [&_p]:my-1.5">
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{content}</ReactMarkdown>
    </div>
  )

  return (
    <div className="px-6 pt-4">
      <div className="rounded-lg border bg-card overflow-hidden">
        <div className="flex items-center gap-2 px-3 py-2 border-b bg-muted/40">
          <FileText className="size-4 shrink-0 text-muted-foreground" />
          <div className="min-w-0 flex-1">
            <p className="text-[13px] font-medium truncate">{title}</p>
            <p className="text-[11px] text-muted-foreground truncate">
              {[docType, source, created].filter(Boolean).join(' · ') || 'Document'}
            </p>
          </div>
          {sourceUrl && (
            <Button
              size="sm"
              variant="ghost"
              className="h-7 px-2 text-xs"
              onClick={() => window.open(sourceUrl, '_blank', 'noopener,noreferrer')}
              title="Open source"
            >
              <ExternalLink className="size-3.5" />
            </Button>
          )}
          <Button
            size="sm"
            variant="ghost"
            className="h-7 px-2 text-xs"
            onClick={download}
            title="Download as Markdown"
          >
            <Download className="size-3.5" />
          </Button>
          <Button
            size="sm"
            variant="outline"
            className="h-7 px-2 text-xs gap-1"
            onClick={() => setOpen(true)}
          >
            <Maximize2 className="size-3.5" />
            Read
          </Button>
        </div>
        <div className="px-4 py-3 max-h-[420px] overflow-y-auto">{body}</div>
      </div>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-w-3xl max-h-[85vh] flex flex-col">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2 text-base">
              <FileText className="size-4 text-muted-foreground" />
              {title}
            </DialogTitle>
          </DialogHeader>
          <div className="overflow-y-auto pr-2">{body}</div>
          <div className="flex items-center gap-2 pt-2 border-t">
            <Button size="sm" variant="outline" className="gap-1.5" onClick={download}>
              <Download className="size-3.5" />
              Download .md
            </Button>
            {sourceUrl && (
              <Button
                size="sm"
                variant="ghost"
                className="gap-1.5"
                onClick={() => window.open(sourceUrl, '_blank', 'noopener,noreferrer')}
              >
                <ExternalLink className="size-3.5" />
                Source
              </Button>
            )}
          </div>
        </DialogContent>
      </Dialog>
    </div>
  )
}
