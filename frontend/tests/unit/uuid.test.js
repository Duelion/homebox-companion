import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';

const source = readFileSync(new URL('../../src/lib/utils/uuid.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, {
	compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
});

function loadUuidWithCrypto(crypto) {
	const exports = {};
	runInNewContext(outputText, { exports, crypto, Uint8Array, Array });
	return exports.createUuidV4;
}

test('prefers native crypto.randomUUID in secure contexts', () => {
	const nativeUuid = '17249a09-a18d-4456-93a3-4cb05a6357c4';
	const createUuidV4 = loadUuidWithCrypto({
		randomUUID: () => nativeUuid,
		getRandomValues: () => {
			throw new Error('Fallback must not run when native crypto.randomUUID exists');
		},
	});
	assert.equal(createUuidV4(), nativeUuid);
});

test('HTTP LAN fallback uses fresh bytes for each ID and preserves UUID v4 formatting', () => {
	const samples = [0x00, 0xff];
	const createUuidV4 = loadUuidWithCrypto({
		getRandomValues: (bytes) => bytes.fill(samples.shift()),
	});
	assert.equal(createUuidV4(), '00000000-0000-4000-8000-000000000000');
	assert.equal(createUuidV4(), 'ffffffff-ffff-4fff-bfff-ffffffffffff');
});
