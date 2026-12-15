/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_API_URL?: string
  /** Host API base URL for status-bar diagnostics, e.g. http://100.x.y.z:8765 */
  readonly VITE_HOST_API_URL?: string
  /** Chrome CDP base URL, e.g. http://100.x.y.z:9222 */
  readonly VITE_CHROME_CDP_URL?: string
  /** FastFlowLM base URL, e.g. http://100.x.y.z:52625 */
  readonly VITE_FLM_URL?: string
}
declare module '@tanstack/react-table';

declare module '@tanstack/history' {
  interface HistoryState {
    /** YAML content carried into the template editor on file import. */
    importedContent?: string
  }
}
