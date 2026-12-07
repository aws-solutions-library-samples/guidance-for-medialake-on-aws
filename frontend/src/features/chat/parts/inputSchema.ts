/** The fields an input request may render. */
export interface SchemaField {
  name: string;
  type: 'string' | 'number' | 'boolean' | 'choice';
  title: string;
  required: boolean;
  options?: string[];
}

const SECRET_WORDS = /pass(word)?|secret|token|api[_-]?key|credential/i;

export function fieldsFromSchema(schema: unknown): SchemaField[] {
  if (!schema || typeof schema !== 'object') return [];
  const s = schema as { properties?: Record<string, Record<string, unknown>>; required?: string[] };
  const required = new Set(s.required ?? []);
  const fields: SchemaField[] = [];
  for (const [name, prop] of Object.entries(s.properties ?? {})) {
    if (SECRET_WORDS.test(name) || prop.format === 'password' || prop.writeOnly === true) continue;
    const title = typeof prop.title === 'string' ? prop.title : name;
    if (Array.isArray(prop.enum)) {
      fields.push({
        name,
        type: 'choice',
        title,
        required: required.has(name),
        options: prop.enum.map(String),
      });
    } else if (prop.type === 'number' || prop.type === 'integer') {
      fields.push({ name, type: 'number', title, required: required.has(name) });
    } else if (prop.type === 'boolean') {
      fields.push({ name, type: 'boolean', title, required: required.has(name) });
    } else if (prop.type === 'string') {
      fields.push({ name, type: 'string', title, required: required.has(name) });
    }
  }
  return fields;
}
