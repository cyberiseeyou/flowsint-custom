import { Extension } from '@tiptap/react'
import { Plugin, PluginKey } from '@tiptap/pm/state'
import { Decoration, DecorationSet } from '@tiptap/pm/view'
import { useGraphStore } from '@/stores/graph-store'
import {
  buildEntityNameIndex,
  findEntityMentions,
  type EntityNameIndex
} from '@/components/sketches/timeline/timeline-utils'

/**
 * Clickable entity mentions in dossier text (Wave 3 F3).
 *
 * Plain-text entity names in an analysis (generated dossiers cite
 * entities as text, not mention nodes) get inline decorations
 * carrying ``data-node-id``. The analysis editor's click handler
 * turns a click into a coordinated graph focus + Evidence tab.
 * Decorations never modify the document, so saved content stays
 * clean prose.
 */

let cachedNodes: unknown = null
let cachedIndex: EntityNameIndex | null = null

const entityIndex = (): EntityNameIndex => {
  const nodes = useGraphStore.getState().nodes
  if (nodes !== cachedNodes || !cachedIndex) {
    cachedNodes = nodes
    cachedIndex = buildEntityNameIndex(nodes)
  }
  return cachedIndex
}

export const EntityHighlight = Extension.create({
  name: 'entityHighlight',

  addProseMirrorPlugins() {
    return [
      new Plugin({
        key: new PluginKey('entityHighlight'),
        props: {
          decorations(state) {
            const index = entityIndex()
            if (index.byName.length === 0) return null
            const decorations: Decoration[] = []
            state.doc.descendants((node, pos) => {
              if (!node.isText || !node.text) return
              findEntityMentions(node.text, index).forEach((range) => {
                decorations.push(
                  Decoration.inline(pos + range.start, pos + range.end, {
                    class: 'dossier-entity-mention',
                    'data-node-id': range.nodeId,
                    title: 'Focus this entity on the graph',
                    style:
                      'cursor:pointer;text-decoration:underline dotted;' +
                      'text-underline-offset:2px;border-radius:2px'
                  })
                )
              })
            })
            return decorations.length
              ? DecorationSet.create(state.doc, decorations)
              : null
          }
        }
      })
    ]
  }
})

export default EntityHighlight
