import { useChat } from '@/hooks/use-chat'
import { memo, useEffect, useRef, useState } from 'react'
import { ChatPanel } from './chat-prompt'
import { Button } from '../ui/button'
import { X, Plus, History, Loader2, CheckCircle2, AlertCircle, Square, Brain } from 'lucide-react'
import { cn } from '@/lib/utils'
import { MemoizedMarkdown } from './memoized-markdown'
import { ChatSkeleton } from './chat-skeleton'
import ChatHistory from './chat-history'
import { CopyButton } from '../copy'
import type { UIMessage } from 'ai'
import { useIsChatActive } from '@/hooks/use-is-chat-active'
import ChatInactive from './chat-inactive'

/**
 * Chat body shared by the floating chat (non-graph routes) and the
 * dockable Assistant panel (sketch workspace). Owns conversation
 * state via useChat; the host owns chrome (card, dock tab, sizing).
 */
export function ChatPanelContent({ onClose }: { onClose?: () => void }) {
  const scrollRef = useRef<HTMLDivElement>(null)
  const [view, setView] = useState<'chat' | 'history'>('chat')

  const {
    messages,
    status,
    sendMessage,
    stop,
    currentChat,
    isLoadingChat,
    createNewChat,
    deleteChatMutation,
    currentChatId
  } = useChat()

  const { exists: isChatActive } = useIsChatActive()
  const isStreaming = status === 'streaming' || status === 'submitted'
  const liveStatusLabel = getLiveExecutionSummary(messages, isStreaming)

  const handleCreateNewChat = () => {
    createNewChat()
    setView('chat')
  }

  const hasMessages = messages.length > 0

  // Scroll only the message container: scrollIntoView would also
  // scroll overflow-hidden ancestors (dock panels, resizable panels)
  // and shift the whole workspace.
  useEffect(() => {
    const el = scrollRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [messages])

  if (!isChatActive) {
    return <ChatInactive onClose={onClose ?? (() => {})} />
  }

  if (view === 'history') {
    return (
      <ChatHistory
        setView={setView}
        deleteChatMutation={deleteChatMutation}
        handleCreateNewChat={handleCreateNewChat}
      />
    )
  }

  return (
    <div className="flex flex-col h-full min-h-0">
      <div className="flex items-center justify-between h-10 p-3 border-b shrink-0">
        <div className="flex w-full items-center justify-between gap-1">
          <div className="flex items-center gap-2 truncate text-ellipsis">
            <Button
              variant="ghost"
              size="icon"
              className="h-6 w-6"
              onClick={handleCreateNewChat}
              title="Create new chat"
            >
              <Plus className="h-3 w-3" />
            </Button>
            <span className="text-sm opacity-60 truncate text-ellipsis">
              {currentChat?.title}
            </span>
          </div>
          <div className="flex items-center gap-2">
            <Button
              variant="ghost"
              size="icon"
              className="h-6 w-6"
              onClick={() => setView('history')}
              title="Chat history"
            >
              <History className="h-3 w-3 opacity-60" />
            </Button>
            {onClose && (
              <Button variant="ghost" size="icon" className="h-6 w-6" onClick={onClose}>
                <X className="h-4 w-4" />
              </Button>
            )}
          </div>
        </div>
      </div>

      <div ref={scrollRef} className="flex flex-col flex-1 overflow-auto min-h-0">
        {isLoadingChat ? (
          <ChatSkeleton />
        ) : hasMessages ? (
          <div className="grow p-4 flex flex-col gap-2">
            {messages.map((message: UIMessage) => (
              <ChatMessageComponent key={message.id} message={message} />
            ))}
          </div>
        ) : null}
        {!hasMessages && !isLoadingChat && (
          <div className="flex-1 flex flex-col items-center justify-center p-8 text-center text-muted-foreground">
            {!currentChatId ? (
              <>
                <div className="relative mb-6">
                  <div className="absolute inset-0 bg-linear-to-r from-primary/20 to-primary/10 rounded-full blur-xl animate-pulse"></div>
                  <div className="relative bg-linear-to-br from-primary/10 to-primary/5 rounded-full p-4 border border-primary/20">
                    <img src="/icon.png" alt="Flowsint" className="h-12 w-12 object-cover" />
                  </div>
                </div>
                <div className="space-y-2 max-w-sm">
                  <h3 className="text-lg font-semibold text-foreground">No conversations yet</h3>
                  <p className="text-sm opacity-70">
                    Start chatting with AI to analyze your investigation data and get insights.
                    Your conversation history will appear here.
                  </p>
                </div>
                <div className="mt-6">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={handleCreateNewChat}
                    className="bg-linear-to-r from-primary/10 to-primary/5 border-primary/20 hover:from-primary/20 hover:to-primary/10"
                  >
                    Start your first chat
                  </Button>
                </div>
              </>
            ) : (
              <>
                <div className="space-y-2 max-w-sm">
                  <h3 className="text-lg font-semibold text-foreground">
                    Start your conversation with <span className="text-primary">Flo</span>
                  </h3>
                  <p className="text-sm opacity-70">
                    Ask me anything about your investigation. Here are some examples:
                  </p>
                </div>
                <div className="mt-6 space-y-3 max-w-md">
                  <div className="text-xs space-y-1">
                    <p className="font-medium text-left">Analysis & Insights</p>
                    <ul className="space-y-1 text-left opacity-60">
                      <li>• "Analyze the connections between these entities"</li>
                      <li>• "What patterns do you see in this data?"</li>
                      <li>• "Summarize the key findings from this investigation"</li>
                    </ul>
                  </div>
                  <div className="text-xs space-y-1">
                    <p className="font-medium text-left">Investigation Help</p>
                    <ul className="space-y-1 text-left opacity-60">
                      <li>• "Suggest next steps for this investigation"</li>
                      <li>• "What should I look for next?"</li>
                      <li>• "Help me organize this investigation"</li>
                    </ul>
                  </div>
                </div>
              </>
            )}
          </div>
        )}
      </div>
      <div className="border-t shrink-0">
        {isStreaming && (
          <div className="flex items-center justify-between gap-2 px-3 py-1.5 bg-muted/50 border-b text-xs">
            <div className="flex items-center gap-2 min-w-0 text-muted-foreground">
              <Loader2 className="h-3.5 w-3.5 animate-spin text-primary shrink-0" />
              <span className="truncate">{liveStatusLabel}</span>
            </div>
            <Button
              type="button"
              variant="destructive"
              size="sm"
              className="h-6 px-2 text-[11px] shrink-0"
              onClick={stop}
            >
              <Square className="h-2.5 w-2.5 fill-current mr-1" />
              Stop
            </Button>
          </div>
        )}
        <ChatPanel onSend={sendMessage} onStop={stop} isLoading={isStreaming} />
      </div>
    </div>
  )
}

function getMessageText(message: UIMessage): string {
  return message.parts
    .filter((p): p is { type: 'text'; text: string } => p.type === 'text')
    .map((p) => p.text)
    .join('')
}

function getToolNameFromPart(part: Record<string, unknown>): string {
  if (typeof part.toolName === 'string' && part.toolName) return part.toolName
  if (typeof part.type === 'string' && part.type.startsWith('tool-')) {
    return part.type.slice('tool-'.length)
  }
  return 'tool'
}

function formatToolInputPreview(input: unknown): string {
  if (!input || typeof input !== 'object') {
    return input ? String(input) : ''
  }
  const obj = input as Record<string, unknown>
  const prioritized = ['enricher_name', 'full_name', 'query', 'node_id', 'layout', 'mode', 'title']
  const parts: string[] = []
  for (const key of prioritized) {
    if (obj[key] !== undefined && obj[key] !== null && obj[key] !== '') {
      parts.push(`${key}=${String(obj[key])}`)
    }
  }
  if (parts.length > 0) return parts.join(', ')
  try {
    return JSON.stringify(input)
  } catch {
    return ''
  }
}

function getLiveExecutionSummary(messages: UIMessage[], isStreaming: boolean): string {
  if (!isStreaming) return ''
  const last = messages[messages.length - 1]
  if (!last || last.role !== 'assistant') return 'Starting AI assistant...'
  const parts = last.parts as Array<Record<string, unknown>>
  for (let i = parts.length - 1; i >= 0; i--) {
    const p = parts[i]
    if (typeof p.type === 'string' && (p.type.startsWith('tool-') || p.type === 'dynamic-tool')) {
      const toolName = getToolNameFromPart(p)
      if (p.state === 'input-available' || p.state === 'input-streaming') {
        const preview = formatToolInputPreview(p.input)
        return preview ? `Running ${toolName} (${preview})` : `Running ${toolName}...`
      }
      return `Finished ${toolName}, continuing...`
    }
    if (p.type === 'reasoning' && typeof p.text === 'string' && p.text.trim()) {
      const lines = p.text.trim().split('\n')
      return lines[lines.length - 1].slice(0, 100)
    }
  }
  return 'AI is thinking...'
}

const ChatMessageComponent = ({ message }: { message: UIMessage }) => {
  const content = getMessageText(message)
  const rawParts = message.parts as Array<Record<string, unknown>>
  const reasoningParts = rawParts.filter((p) => p.type === 'reasoning')
  const toolParts = rawParts.filter(
    (p) =>
      typeof p.type === 'string' &&
      (p.type.startsWith('tool-') || p.type === 'dynamic-tool')
  )

  if (message.role === 'assistant')
    return (
      <MessageContainer copyContent={content}>
        <div className={cn('justify-start', 'flex w-full border rounded-lg')}>
          <div className={cn('w-full', 'p-3 rounded-xl max-w-full', 'flex flex-col gap-2')}>
            {(reasoningParts.length > 0 || toolParts.length > 0) && (
              <div className="flex flex-col gap-1.5 border-b pb-2 text-xs">
                {reasoningParts.map((part, idx) => {
                  const text = typeof part.text === 'string' ? part.text : ''
                  if (!text.trim()) return null
                  const isThinking = part.state === 'streaming'
                  return (
                    <div
                      key={String(part.id ?? idx)}
                      className="flex items-start gap-1.5 text-muted-foreground bg-muted/40 px-2.5 py-1.5 rounded"
                    >
                      <Brain
                        className={cn(
                          'h-3.5 w-3.5 mt-0.5 shrink-0',
                          isThinking && 'animate-pulse text-primary'
                        )}
                      />
                      <span className="whitespace-pre-wrap break-words">{text}</span>
                    </div>
                  )
                })}
                {toolParts.map((part, idx) => {
                  const toolName = getToolNameFromPart(part)
                  const state = String(part.state ?? '')
                  const isRunning =
                    state === 'input-available' || state === 'input-streaming'
                  const outputObj =
                    part.output && typeof part.output === 'object'
                      ? (part.output as Record<string, unknown>)
                      : null
                  const isStopped = outputObj?.status === 'stopped'
                  const isError =
                    state === 'output-error' ||
                    (Boolean(outputObj?.error) && !isStopped)
                  const inputPreview = formatToolInputPreview(part.input)
                  const errorText =
                    typeof part.errorText === 'string'
                      ? part.errorText
                      : typeof outputObj?.error === 'string'
                        ? outputObj.error
                        : ''
                  return (
                    <div
                      key={String(part.toolCallId ?? idx)}
                      className="flex flex-col gap-1 bg-muted/60 border rounded px-2.5 py-1.5"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2 min-w-0">
                          {isRunning ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin text-primary shrink-0" />
                          ) : isError ? (
                            <AlertCircle className="h-3.5 w-3.5 text-destructive shrink-0" />
                          ) : (
                            <CheckCircle2 className="h-3.5 w-3.5 text-emerald-500 shrink-0" />
                          )}
                          <span className="font-semibold text-foreground shrink-0">
                            {toolName}
                          </span>
                          {inputPreview && (
                            <span className="text-muted-foreground truncate">
                              {inputPreview}
                            </span>
                          )}
                        </div>
                        <span className="text-[10px] uppercase tracking-wider opacity-70 shrink-0">
                          {isRunning
                            ? 'Running'
                            : isStopped
                              ? 'Stopped'
                              : isError
                                ? 'Failed'
                                : 'Done'}
                        </span>
                      </div>
                      {isError && errorText && (
                        <p className="text-[11px] text-destructive pl-5 break-words">
                          {errorText}
                        </p>
                      )}
                    </div>
                  )
                })}
              </div>
            )}
            {content && <MemoizedMarkdown id={message.id} content={content} />}
          </div>
        </div>
      </MessageContainer>
    )

  return (
    <MessageContainer copyContent={content}>
      <div className={cn('items-end', 'flex w-full flex-col gap-2')}>
        <div
          className={cn(
            'bg-muted-foreground/5 max-w-[80%] border border-border',
            'p-1 rounded-lg',
            'flex flex-col items-end overflow-x-hidden'
          )}
        >
          <span className="px-3">
            <MemoizedMarkdown id={message.id} content={content} />
          </span>
        </div>
      </div>
    </MessageContainer>
  )
}

const MessageContainer = memo(
  ({ children, copyContent }: { children: React.ReactNode; copyContent?: string }) => {
    return (
      <div className="relative group/msg">
        {children}
        <div className="flex items-center justify-end z-1 ">
          <div className="group-hover/msg:opacity-100 border -mt-1 opacity-0 bg-background rounded">
            <CopyButton content={copyContent ?? ''} />
          </div>
        </div>
      </div>
    )
  }
)
