// Patched Flowsint chat-inactive component (flowsint-app).
//
// Drop-in replacement for
// flowsint-app/src/components/chat/chat-inactive.tsx.
// The stock key-gate only mentions MISTRAL_API_KEY; this version also
// accepts OPENAI_API_KEY, which is the key name the FLM setup uses
// (see key_repository.py / key_service.py patches).
//
// Apply with: cp docker/patches/chat_inactive.tsx \
//     <flowsint>/flowsint-app/src/components/chat/chat-inactive.tsx

import { Link } from '@tanstack/react-router'
import { KeyRound, X } from 'lucide-react'
import { Button } from '@/components/ui/button'

export default function ChatInactive({ onClose }: { onClose: any }) {
  return (
    <div className="flex flex-col h-full items-center justify-center relative py-16 px-4">
      <Button
        variant="ghost"
        size="icon"
        className="h-6 w-6 absolute top-3 right-3"
        onClick={onClose}
      >
        <X className="h-4 w-4" />
      </Button>
      <div className="w-14 h-14 mb-5 text-muted-foreground/30">
        <KeyRound className="w-full h-full" strokeWidth={1.5} />
      </div>
      <h3 className="text-sm font-medium text-foreground mb-1">API key required</h3>
      <p className="text-sm text-muted-foreground text-center max-w-[260px] mb-5">
        Add a <code className="text-xs bg-muted px-1.5! py-0.5! rounded">MISTRAL_API_KEY</code> or{' '}
        <code className="text-xs bg-muted px-1.5! py-0.5! rounded">OPENAI_API_KEY</code> in
        your vault to start using the chat assistant
      </p>
      <Link to="/dashboard/vault">
        <Button size="sm" className="h-8 text-xs gap-1.5">
          Go to Vault
        </Button>
      </Link>
    </div>
  )
}
