/// <reference types="vite/client" />
declare module '@tanstack/react-table';

declare module '@tanstack/history' {
  interface HistoryState {
    /** YAML content carried into the template editor on file import. */
    importedContent?: string
  }
}
