import { describe, expect, it } from 'vitest'
import type { SketchTimeline } from '@/api/timeline-service'
import {
  buildEntityNameIndex,
  buildTimeScale,
  computeTemporalBrush,
  extractDossierClaims,
  matchEntitiesInText
} from './timeline-utils'

const timeline = (): SketchTimeline => ({
  sketch_id: 'sk-1',
  generated_at: '2026-12-02T00:00:00Z',
  events: [
    {
      id: 'ev-dissolution',
      kind: 'dissolution',
      title: 'Dissolution filed',
      event: 'Court record',
      date: '2022-09-19',
      start: '2022-09-19',
      end: '2022-09-19',
      precision: 'day',
      entity: { id: 'n-case', uuid: 'u-case', label: 'Case', type: 'courtcase', role: '' },
      related_entities: [],
      entity_ids: ['n-case', 'n-farrah', 'n-kover'],
      entity_uuids: ['u-case', 'u-farrah', 'u-kover'],
      edge_ids: ['e2'],
      edge_uuids: ['ue2'],
      focus_node_id: 'n-kover',
      focus_node_uuid: 'u-kover',
      lane_id: 'u-farrah',
      lane_node_id: 'n-farrah',
      lane_label: 'Farrah L Johnson',
      who: '',
      relationship: '',
      why: '',
      source: 'indiana_mycase',
      evidence: [],
      historical: true,
      highlight: true
    }
  ],
  lanes: [],
  highlights: [],
  activity: {
    nodes: [
      { node_id: 'n-old', node_uuid: 'u-old', start: '1999-01-20', end: '1999-01-20', basis: 'event:court_case' },
      { node_id: 'n-kover', node_uuid: 'u-kover', start: '2019-12-13', end: '2022-09-19', basis: 'event:marriage_license' }
    ],
    edges: [
      { edge_id: 'e-old', edge_uuid: 'ue-old', start: '1999-01-20', end: '1999-01-20', basis: 'event:court_case' }
    ]
  },
  bounds: { start: '1999-01-20', end: '2022-09-19' },
  primary_node_ids: ['n-farrah'],
  counts: { events: 1, historical_events: 1, highlights: 1, lanes: 1 }
})

describe('computeTemporalBrush', () => {
  it('activates era entities and keeps the primary lit', () => {
    const brush = computeTemporalBrush(timeline(), '2019-01-01', '2022-12-31', [
      { id: 'e2', source: 'n-kover', target: 'n-case' },
      { id: 'e-old', source: 'n-farrah', target: 'n-old' }
    ])
    expect(brush.nodeIds).toContain('n-kover')
    expect(brush.nodeIds).toContain('n-case')
    expect(brush.nodeIds).toContain('n-farrah')
    expect(brush.nodeIds).not.toContain('n-old')
    expect(brush.edgeIds).toContain('e2')
    expect(brush.edgeIds).not.toContain('e-old')
    expect(brush.linkKeys).toContain('n-kover-n-case')
    expect(brush.label).toContain('2019')
  })

  it('builds a padded scale with year ticks', () => {
    const scale = buildTimeScale({ start: '1999-01-20', end: '2022-09-19' })
    expect(scale.fraction('1999-01-20')).toBeGreaterThan(0)
    expect(scale.fraction('2022-09-19')).toBeLessThan(1)
    expect(scale.dateAt(scale.fraction('2019-12-13'))).toBe('2019-12-13')
    expect(scale.yearTicks.length).toBeGreaterThan(3)
  })
})

describe('claim matching', () => {
  const index = buildEntityNameIndex([
    {
      id: 'n-farrah',
      nodeLabel: 'Farrah L Johnson',
      nodeProperties: { aliases: ['Farrah Johnson'], legal_name: 'Farrah L Johnson' }
    },
    { id: 'n-kover', nodeLabel: 'Zoltan Kover', nodeProperties: {} },
    { id: 'n-case', nodeLabel: '84D01-2209-DN-005902', nodeProperties: {} }
  ])

  it('matches longest names on word boundaries', () => {
    const ids = matchEntitiesInText(
      'Farrah L Johnson and Zoltan Kover appear in 84D01-2209-DN-005902.',
      index
    )
    expect(ids).toEqual(['n-farrah', 'n-kover', 'n-case'])
    expect(matchEntitiesInText('Johnsonville is a town.', index)).toEqual([])
  })

  it('extracts claims under their headings', () => {
    const doc = {
      type: 'doc',
      content: [
        { type: 'heading', attrs: { level: 2 }, content: [{ type: 'text', text: 'Timeline' }] },
        {
          type: 'bulletList',
          content: [
            {
              type: 'listItem',
              content: [
                {
                  type: 'paragraph',
                  content: [
                    { type: 'text', text: '2022-09-19 — Dissolution filed for Farrah L Johnson and Zoltan Kover.' }
                  ]
                }
              ]
            },
            {
              type: 'listItem',
              content: [
                {
                  type: 'paragraph',
                  content: [{ type: 'text', text: 'No entities here at all.' }]
                }
              ]
            }
          ]
        }
      ]
    }
    const claims = extractDossierClaims(doc, index)
    expect(claims).toHaveLength(1)
    expect(claims[0].section).toBe('Timeline')
    expect(claims[0].nodeIds).toEqual(['n-farrah', 'n-kover'])
  })
})
