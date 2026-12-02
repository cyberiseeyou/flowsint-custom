/**
 * Canonical route paths for the Settings section and related surfaces.
 *
 * Other tracks (vault wiring, registry browser, launch dialog) should
 * import these constants instead of hard-coding paths, so deep links
 * stay correct if the settings tree moves again.
 */
export const SETTINGS_ROUTES = {
  root: '/dashboard/settings',
  vault: '/dashboard/settings/vault',
  profile: '/dashboard/settings/profile',
  display: '/dashboard/settings/display',
  customTypes: '/dashboard/settings/custom-types',
  templates: '/dashboard/settings/templates',
  shortcuts: '/dashboard/settings/shortcuts'
} as const

/** Top-level Enrichers registry browser (filled by the registry track). */
export const ENRICHERS_ROUTE = '/dashboard/enrichers' as const
