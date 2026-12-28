import { readFile } from 'node:fs/promises';
import ts from 'typescript';

let moduleId = 0;
// Share compilation only. Every import still gets fresh module state and bindings.
const compiledModules = new Map();
export async function loadModule(path, bindings = {}) {
	if (!compiledModules.has(path)) {
		const source = await readFile(new URL(`../../src/lib/${path}`, import.meta.url), 'utf8');
		const compiled = ts.transpile(source.replace(/^import[\s\S]*?;\s*$/gm, ''), {
			target: ts.ScriptTarget.ES2022,
			module: ts.ModuleKind.ES2022,
		});
		compiledModules.set(path, compiled);
	}
	const compiled = compiledModules.get(path);
	const id = `homeboxTestModule${moduleId++}`;
	globalThis[id] = bindings;
	try {
		return await import(
			`data:text/javascript,${encodeURIComponent(`const { ${Object.keys(bindings).join(', ')} } = globalThis.${id};\n${compiled}`)}`
		);
	} finally {
		delete globalThis[id];
	}
}
