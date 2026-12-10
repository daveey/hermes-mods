// Dependency-free inspection of the static disk-plugin module graph.
import { readFile, realpath } from 'node:fs/promises'
import { dirname, relative, resolve, sep } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

export const allowedImports = new Set(['@hermes/plugin-sdk', 'react', 'react/jsx-runtime'])

// Tokenize enough JavaScript to distinguish import declarations from comments,
// strings, regexps and template text. Keep source offsets for exact rewrites.
function tokens(source) {
  const out = []
  let i = 0
  const expressionPrefix = new Set(['(', '[', '{', '=', ':', ',', ';', '!', '?', '&', '|', 'return', 'throw', '=>'])
  function scan(templateExpression = false) {
    let braces = 0
    while (i < source.length) {
      const start = i, c = source[i], next = source[i + 1]
      if (/\s/.test(c)) { i++; continue }
      if (c === '/' && next === '/') { while (i < source.length && source[i] !== '\n') i++; continue }
      if (c === '/' && next === '*') {
        const end = source.indexOf('*/', i + 2)
        if (end < 0) throw Error('Unterminated module comment')
        i = end + 2; continue
      }
      if (c === '"' || c === "'") {
        i++
        let escaped = false
        while (i < source.length && source[i] !== c) {
          if (source[i] === '\\') { escaped = true; i++ }
          i++
        }
        if (i >= source.length) throw Error('Unterminated module string')
        i++
        out.push({ value: source.slice(start + 1, i - 1), start, end: i, string: true, escaped })
        continue
      }
      if (c === '`') {
        i++
        while (i < source.length) {
          if (source[i] === '\\') { i += 2; continue }
          if (source[i] === '`') { i++; break }
          if (source[i] === '$' && source[i + 1] === '{') {
            i += 2; out.push({ value: '{' }); scan(true); out.push({ value: '}' }); continue
          }
          i++
        }
        out.push({ value: '<template>', start, end: i })
        continue
      }
      // A slash after an expression prefix begins a regexp, not an import.
      if (c === '/' && (!out.length || expressionPrefix.has(out.at(-1).value))) {
        i++
        let inClass = false
        while (i < source.length) {
          const ch = source[i++]
          if (ch === '\\') { i++; continue }
          if (ch === '[') inClass = true
          if (ch === ']') inClass = false
          if (ch === '/' && !inClass) break
        }
        while (/[a-z]/i.test(source[i] || '') && i < source.length) i++
        out.push({ value: '<regexp>', start, end: i }); continue
      }
      if (/[A-Za-z_$]/.test(c)) {
        i++
        while (i < source.length && /[\w$]/.test(source[i])) i++
        out.push({ value: source.slice(start, i), start, end: i }); continue
      }
      i++
      if (templateExpression && c === '}' && braces === 0) return
      if (c === '{') braces++
      if (c === '}') braces--
      out.push({ value: c, start, end: i })
    }
  }
  scan()
  return out
}

export function moduleSpecifiers(source) {
  const list = tokens(source), imports = []
  for (let i = 0; i < list.length; i++) {
    const token = list[i]
    if (token.string || !['import', 'export'].includes(token.value)) continue
    if (list[i - 1]?.value === '.') continue // object.import is not module syntax
    if (token.value === 'import' && list[i + 1]?.value === '(') throw Error('Dynamic imports are not supported')
    if (token.value === 'import' && list[i + 1]?.value === '.') throw Error('import.meta is not supported')
    let specifier
    if (token.value === 'import' && list[i + 1]?.string) specifier = list[i + 1]
    else if (token.value === 'import' || ['*', '{'].includes(list[i + 1]?.value)) {
      // Named imports/exports may contain braces, but their source must follow
      // `from`. Stop at a declaration's terminator rather than crossing it.
      for (let j = i + 1; j < list.length; j++) {
        if (list[j].value === ';') break
        if (list[j].value === 'from' && list[j + 1]?.string) { specifier = list[j + 1]; break }
        if (j > i + 1 && ['import', 'export'].includes(list[j].value)) break
      }
    }
    if (specifier) {
      if (specifier.escaped) throw Error('Escaped module specifiers are not supported')
      imports.push({ specifier: specifier.value, start: specifier.start, end: specifier.end })
    }
  }
  return imports
}

export function isSiblingSpecifier(specifier) {
  return /^\.\/(?:[A-Za-z0-9_-][A-Za-z0-9._-]*\/)*[A-Za-z0-9_-][A-Za-z0-9._-]*\.m?js$/.test(specifier)
}

export async function readModuleGraph(entry = new URL('../plugin.js', import.meta.url)) {
  const entryPath = entry instanceof URL ? fileURLToPath(entry) : resolve(entry)
  // Establish confinement from the requested plugin directory, before resolving
  // the entry itself: a symlinked plugin.js must not redefine the trusted root.
  const root = await realpath(dirname(entryPath)), graph = new Map(), visiting = new Set()
  async function visit(file) {
    file = await realpath(file)
    const local = relative(root, file)
    if (local === '..' || local.startsWith(`..${sep}`) || local.startsWith(sep)) throw Error(`Module escapes plugin directory: ${file}`)
    if (visiting.has(file)) throw Error(`Cyclic module graph: ${[...visiting, file].join(' -> ')}`)
    if (graph.has(file)) return file
    visiting.add(file)
    const source = await readFile(file, 'utf8'), imports = moduleSpecifiers(source)
    const module = { file, url: pathToFileURL(file), source, imports }
    for (const dependency of imports) {
      if (allowedImports.has(dependency.specifier)) continue
      if (!isSiblingSpecifier(dependency.specifier)) throw Error(`Unsupported module import ${JSON.stringify(dependency.specifier)} in ${file}`)
      dependency.file = await visit(resolve(dirname(file), dependency.specifier))
    }
    visiting.delete(file)
    graph.set(file, module)
    return file
  }
  await visit(entryPath)
  return graph // dependencies precede their importers
}

export async function pluginSource(entry) {
  return [...(await readModuleGraph(entry)).values()].map(({ source }) => source).join('\n')
}
