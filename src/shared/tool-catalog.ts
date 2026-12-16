import catalog from '../../runtime/openpilot_runtime/agent/catalog.json'

export type CatalogId = keyof typeof catalog.tools
export type ExtensionId = {
  [Key in CatalogId]: typeof catalog.tools[Key] extends { reason: string } ? never : Key
}[CatalogId]

export function catalogId(value: unknown): value is CatalogId {
  return typeof value === 'string' && Object.hasOwn(catalog.tools, value)
}

export function extensionId(value: unknown): value is ExtensionId {
  return catalogId(value) && catalog.tools[value].entry !== 'registered'
}

export const extensions = catalog.tools
export const extensionNames = Object.fromEntries(
  Object.entries(extensions).map(([id, item]) => [id, item.name])
) as Record<CatalogId, string>

interface Field {
  type: string
  minimum?: number
  maximum?: number
  minLength?: number
  maxLength?: number
  pattern?: string
  enum?: string[]
}
export const fields: Record<string, Field> = catalog.fields

export function validExtensionInput(id: ExtensionId, input: Record<string, unknown>): boolean {
  const entries = Object.entries(extensions[id].inputs)
  return Object.keys(input).length === entries.length && entries.every(([name, type]) => {
    if (!Object.hasOwn(input, name)) return false
    const schema = fields[type]
    const value = input[name]
    if (schema.type === 'integer') {
      return typeof value === 'number' && Number.isSafeInteger(value) &&
        value >= schema.minimum! && value <= schema.maximum!
    }
    if (schema.type === 'boolean') return typeof value === 'boolean'
    if (typeof value !== 'string' || /[\u0000\uD800-\uDFFF]/u.test(value)) return false
    if (schema.enum) return schema.enum.includes(value)
    const size = [...value].length
    return (type === 'text' || !!value.trim()) && size >= schema.minLength! && size <= schema.maxLength! &&
      (!schema.pattern || new RegExp(schema.pattern).test(value))
  })
}
