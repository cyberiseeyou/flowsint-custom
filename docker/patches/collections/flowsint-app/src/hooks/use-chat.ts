import { useEffect, useMemo, useRef } from 'react'
import { useChat as useAIChat } from '@ai-sdk/react'
import { useMutation, useQueryClient, useQuery } from '@tanstack/react-query'
import { toast } from 'sonner'
import { chatCRUDService } from '@/api/chat-service'
import { activityService } from '@/api/activity-service'
import { createChatTransport } from '@/api/chat-transport'
import { useChatState } from '@/stores/use-chat-store'
import { useCollectionStore } from '@/stores/collection-store'
import { useParams } from '@tanstack/react-router'
import { queryKeys } from '@/api/query-keys'
import type { UIMessage } from 'ai'
import { toUIMessage, type ChatMessage } from '@/types/chat'

export const useChat = () => {
  const currentChatId = useChatState((s) => s.currentChatId)
  const setCurrentChatId = useChatState((s) => s.setCurrentChatId)
  const deleteChat = useChatState((s) => s.deleteChat)
  const { investigationId, id: paramSketchId } = useParams({ strict: false }) as {
    investigationId?: string
    id?: string
  }
  const storeSketchId = useCollectionStore((s) => s.sketchId)
  const queryClient = useQueryClient()

  const transport = useMemo(
    () => (currentChatId ? createChatTransport(currentChatId) : undefined),
    [currentChatId]
  )

  // Fetch current chat data with messages
  const { data: currentChat, isLoading: isLoadingChat } = useQuery({
    queryKey: queryKeys.chats.detail(currentChatId!),
    queryFn: () => chatCRUDService.getById(currentChatId!),
    enabled: !!currentChatId,
    refetchOnWindowFocus: false
  })

  // AI SDK useChat
  const { messages, status, sendMessage, stop, setMessages } = useAIChat({
    id: currentChatId ?? undefined,
    transport,
    onFinish: () => {
      if (currentChatId) {
        queryClient.invalidateQueries({ queryKey: queryKeys.chats.detail(currentChatId) })
      }
    },
    onError: (error) => {
      console.error('Chat error:', error)
      toast.error(
        'Failed to get AI response: ' + (error instanceof Error ? error.message : 'Unknown error')
      )
    }
  })

  // Sync server-loaded messages when switching chats
  const prevChatIdRef = useRef(currentChatId)
  useEffect(() => {
    if (currentChatId !== prevChatIdRef.current) {
      setMessages([])
      prevChatIdRef.current = currentChatId
    }
  }, [currentChatId, setMessages])

  useEffect(() => {
    if (!currentChat?.messages?.length) return
    const loaded: UIMessage[] = currentChat.messages.map((m: ChatMessage) => toUIMessage(m))
    setMessages((prev) => {
      if (prev.length === 0) return loaded
      const lastPrev = prev[prev.length - 1]
      const lastLoaded = loaded[loaded.length - 1]
      if (lastPrev?.role === 'assistant' && lastLoaded?.role === 'assistant') {
        const extraParts = lastPrev.parts.filter(
          (p: { type: string }) =>
            p.type === 'reasoning' ||
            p.type.startsWith('tool-') ||
            p.type === 'dynamic-tool'
        )
        if (extraParts.length > 0) {
          const prevText = lastPrev.parts
            .filter((p): p is { type: 'text'; text: string } => p.type === 'text')
            .map((p) => p.text)
            .join('')
          const loadedText = lastLoaded.parts
            .filter((p): p is { type: 'text'; text: string } => p.type === 'text')
            .map((p) => p.text)
            .join('')
          if (prevText && prevText === loadedText) {
            const updated = [...loaded]
            updated[updated.length - 1] = {
              ...lastLoaded,
              metadata: lastPrev.metadata,
              parts: [...extraParts, ...lastLoaded.parts]
            }
            return updated
          }
        }
      }
      return loaded
    })
  }, [currentChat, setMessages])

  // Mutation to create a new chat
  const createChatMutation = useMutation({
    mutationFn: async ({ title, description }: { title: string; description?: string }) => {
      const chatData = {
        title,
        description: description || '',
        investigation_id: investigationId
      }
      return await chatCRUDService.create(JSON.stringify(chatData))
    },
    onSuccess: (data) => {
      queryClient.invalidateQueries({ queryKey: queryKeys.chats.list })
      setCurrentChatId(data.id)
      toast.success('New chat created successfully!')
    },
    onError: (error) => {
      console.error('Error creating chat:', error)
      toast.error(
        'Failed to create chat: ' + (error instanceof Error ? error.message : 'Unknown error')
      )
    }
  })

  // Mutation to delete a chat
  const deleteChatMutation = useMutation({
    mutationFn: async (chatId: string) => {
      deleteChat(chatId)
      return await chatCRUDService.delete(chatId)
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.chats.list })
      toast.success('Chat deleted successfully!')
    },
    onError: (error) => {
      console.error('Error deleting chat:', error)
      toast.error(
        'Failed to delete chat: ' + (error instanceof Error ? error.message : 'Unknown error')
      )
    }
  })

  const resolvedSketchId = useMemo(() => {
    if (storeSketchId) return storeSketchId
    if (paramSketchId) return paramSketchId
    for (let i = messages.length - 1; i >= 0; i--) {
      const meta = messages[i]?.metadata as { sketchId?: string } | undefined
      if (meta?.sketchId) return meta.sketchId
    }
    return null
  }, [storeSketchId, paramSketchId, messages])

  const buildBodyOptions = (context?: string[]) => {
    const sketchId = storeSketchId || paramSketchId
    const body: Record<string, unknown> = {}
    if (context?.length) body.context = context
    if (sketchId) body.sketch_id = sketchId
    return Object.keys(body).length > 0 ? { body } : undefined
  }

  const handleSendMessage = async (text: string, context?: string[]) => {
    if (!text.trim()) {
      toast.error('Please enter a prompt')
      return
    }

    const bodyOptions = buildBodyOptions(context)

    // Auto-create chat if none exists
    if (!currentChatId) {
      const chatTitle = 'New Chat'

      try {
        const newChat = await createChatMutation.mutateAsync({
          title: chatTitle,
          description: 'Chat created from analysis'
        })
        if (!newChat?.id) return
        // sendMessage will fire once transport updates via the new currentChatId
        // but we need to wait for the next render, so we queue the send
        queuedMessageRef.current = { text, context }
      } catch (error) {
        console.error('Failed to create chat:', error)
      }
      return
    }

    sendMessage({ role: 'user', parts: [{ type: 'text', text }] }, bodyOptions)
  }

  // Handle queued message after chat creation
  const queuedMessageRef = useRef<{ text: string; context?: string[] } | null>(null)
  useEffect(() => {
    if (queuedMessageRef.current && currentChatId && transport) {
      const { text, context } = queuedMessageRef.current
      queuedMessageRef.current = null
      const bodyOptions = buildBodyOptions(context)
      setTimeout(() => {
        sendMessage({ role: 'user', parts: [{ type: 'text', text }] }, bodyOptions)
      }, 50)
    }
  }, [currentChatId, transport, sendMessage])

  const stopAIWork = async () => {
    stop()
    if (resolvedSketchId) {
      try {
        await activityService.stopAll(resolvedSketchId, 'Stopped from chat panel')
        queryClient.invalidateQueries({
          queryKey: queryKeys.activity.bySketch(resolvedSketchId)
        })
      } catch (error) {
        console.error('Failed to send backend stop signal:', error)
      }
    }
  }

  const createNewChat = async (title?: string) => {
    const chatTitle = title || 'New Chat #' + (Math.floor(Math.random() * 900) + 1000)

    try {
      await createChatMutation.mutateAsync({
        title: chatTitle,
        description: 'Chat created from analysis'
      })
    } catch (error) {
      console.error('Failed to create new chat:', error)
    }
  }

  const deleteCurrentChat = async () => {
    if (!currentChatId) {
      toast.error('No chat to delete')
      return
    }
    try {
      await deleteChatMutation.mutateAsync(currentChatId)
    } catch (error) {
      console.error('Failed to delete chat:', error)
    }
  }

  const switchToChat = (chatId: string) => {
    setCurrentChatId(chatId)
  }

  return {
    messages,
    status,
    sendMessage: handleSendMessage,
    stop: stopAIWork,
    activeSketchId: resolvedSketchId,
    setMessages,
    currentChat,
    isLoadingChat,
    createNewChat,
    deleteCurrentChat,
    switchToChat,
    currentChatId,
    createChatMutation,
    deleteChatMutation
  }
}
