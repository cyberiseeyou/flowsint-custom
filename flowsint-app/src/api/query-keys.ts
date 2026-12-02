// Simple query key factory that actually works
export const queryKeys = {
  // Auth related queries
  auth: {
    session: ['auth', 'session'],
    currentUser: ['auth', 'currentUser']
  },

  // Investigations
  investigations: {
    list: ['investigations', 'list'],
    detail: (investigationId: string) => ['investigations', investigationId],
    sketches: (investigationId: string) => [investigationId, 'sketches'],
    analyses: (investigationId: string) => [investigationId, 'analyses'],
    flows: (investigationId: string) => [investigationId, 'flows'],
    collaborators: (investigationId: string) => ['investigations', investigationId, 'collaborators'],
    dashboard: ['investigations', 'dashboard'],
    selector: (investigationId: string) => ['dashboard', 'selector', investigationId]
  },

  // Sketches/Graphs
  sketches: {
    list: ['sketches', 'list'],
    detail: (sketchId: string) => ['sketches', sketchId],
    byInvestigation: (investigationId: string) => [investigationId, 'sketches'],
    graph: (investigationId: string, sketchId: string) => [investigationId, 'graph', sketchId],
    types: ['sketches', 'types'],
    dashboard: (investigationId: string) => ['dashboard', 'investigation', investigationId]
  },

  // Analyses
  analyses: {
    list: ['analyses', 'list'],
    detail: (analysisId: string) => ['analyses', analysisId],
    byInvestigation: (investigationId: string) => [investigationId, 'analyses'],
    dashboard: (investigationId: string) => ['analyses', investigationId]
  },

  // Flows
  flows: {
    list: ['flows', 'list'],
    detail: (flowId: string) => ['flows', flowId],
    byInvestigation: (investigationId: string) => [investigationId, 'flows'],
    executions: (flowId: string) => ['flows', flowId, 'executions'],
    execution: (executionId: string) => ['flows', 'executions', executionId],
    sketchExecutions: (sketchId: string) => ['flows', 'sketch', sketchId, 'executions']
  },

  // Chats
  chats: {
    list: ['chats', 'list'],
    detail: (chatId: string) => ['chats', chatId],
    byInvestigation: (investigationId: string) => [investigationId, 'chats'],
    messages: (chatId: string) => [chatId, 'messages']
  },

  // API Keys
  keys: {
    list: ['keys'],
    detail: (keyId: string) => ['keys', keyId],
    providers: ['keys', 'providers']
  },

  // Logs/Events
  logs: {
    bySketch: (sketchId: string) => [sketchId, 'logs']
  },

  // AI activity feed
  activity: {
    bySketch: (sketchId: string) => [sketchId, 'activity']
  },

  // Derivation lineage + enricher tree
  lineage: {
    bySketch: (sketchId: string) => [sketchId, 'lineage']
  },
  enricherTree: {
    bySketch: (sketchId: string) => [sketchId, 'enricher-tree']
  },

  // Action Items
  actionItems: ['actionItems'],

  // Scans
  scans: {
    list: ['scans', 'list'],
    detail: (scanId: string) => ['scans', scanId]
  },

  // Enrichers
  enrichers: {
    list: ['enrichers', 'list'],
    detail: (enricherId: string) => ['enrichers', enricherId],
    registry: ['enrichers', 'registry'],
    registryDetail: (enricherName: string) => ['enrichers', 'registry', enricherName]
  }
}

// Export individual key groups for easier imports
export const authKeys = queryKeys.auth
export const investigationKeys = queryKeys.investigations
export const sketchKeys = queryKeys.sketches
export const analysisKeys = queryKeys.analyses
export const flowKeys = queryKeys.flows
export const chatKeys = queryKeys.chats
export const keyKeys = queryKeys.keys
export const logKeys = queryKeys.logs
export const activityKeys = queryKeys.activity
export const actionItemKeys = queryKeys.actionItems
export const scanKeys = queryKeys.scans
export const enricherKeys = queryKeys.enrichers
