import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import ts from 'typescript';

let moduleId = 0;
async function service(overrides = {}) {
	const source = await readFile(
		new URL('../../src/lib/workflows/settings.svelte.ts', import.meta.url),
		'utf8'
	);
	const state = (value) => value;
	state.snapshot = structuredClone;
	const bindings = {
		$state: state,
		getEmptyPreferences: () => ({ name: null }),
		log: { error() {} },
		getMcpActivity: async () => ({ logs: '', filename: null }),
		downloadMcpActivity() {},
		downloadLLMDebugLogs() {},
		downloadLogs() {},
		clearLogBuffer() {},
		getLogs: async () => ({ logs: '', filename: null }),
		getLLMDebugLogs: async () => ({ logs: '', filename: null }),
		fieldPreferences: {},
		customFields: {},
		window: { setTimeout: () => 1, clearTimeout() {} },
		...overrides,
	};
	const id = `settingsTest${moduleId++}`;
	globalThis[id] = bindings;
	const compiled = ts.transpile(source.replace(/^import[\s\S]*?;\s*$/gm, ''), {
		target: ts.ScriptTarget.ES2022,
		module: ts.ModuleKind.ES2022,
	});
	const module = await import(
		`data:text/javascript,${encodeURIComponent(`const { ${Object.keys(bindings).join(', ')} } = globalThis.${id};\n${compiled}`)}`
	);
	delete globalThis[id];
	return module.settingsService;
}

function deferred() {
	let resolve;
	const promise = new Promise((done) => (resolve = done));
	return { promise, resolve };
}

for (const panel of [
	{
		api: 'getMcpActivity',

		data: 'mcpActivity',
	},
	{
		api: 'getLogs',

		data: 'serverLogs',
	},
	{
		api: 'getLLMDebugLogs',

		data: 'llmDebugLog',
	},
]) {
	test(`${panel.data} failure stays expanded and refresh retains cached diagnostics`, async () => {
		let fail = true;
		const cached = { logs: 'diagnostic', filename: 'test.log' };
		const settings = await service({
			[panel.api]: async () => {
				if (fail) throw new Error('Temporary failure');
				return cached;
			},
		});
		await settings[panel.data].toggle();
		assert.equal(settings[panel.data].open, true);
		assert.equal(settings[panel.data].error, 'Temporary failure');
		fail = false;
		await settings[panel.data].refresh();
		assert.equal(settings[panel.data].error, null);
		assert.deepEqual(settings[panel.data].file, cached);
		fail = true;
		await settings[panel.data].refresh();
		assert.deepEqual(settings[panel.data].file, cached);
		assert.equal(settings[panel.data].error, 'Temporary failure');
	});

	test(`${panel.data} reset ignores pending completions and permits a new request`, async () => {
		const old = deferred();
		let calls = 0;
		const settings = await service({
			[panel.api]: () =>
				++calls === 1 ? old.promise : Promise.resolve({ logs: 'current', filename: 'new.log' }),
		});
		const pending = settings[panel.data].toggle();
		settings.reset();
		await settings[panel.data].toggle();
		old.resolve({ logs: 'stale', filename: 'old.log' });
		await pending;
		assert.equal(settings[panel.data].file.logs, 'current');
		assert.equal(settings[panel.data].loading, false);
	});

	test(`${panel.data} clears diagnostics and ignores pending responses on teardown`, async () => {
		const old = deferred();
		let signal;
		const settings = await service({
			[panel.api]: (_lines, requestSignal) => {
				signal = requestSignal;
				return old.promise;
			},
		});
		const pending = settings[panel.data].toggle();
		settings.cleanup();
		assert.equal(signal.aborted, true);
		old.resolve({ logs: 'stale', filename: 'old.log' });
		await pending;
		assert.equal(settings[panel.data].file, null);
		assert.equal(settings[panel.data].open, false);
		assert.equal(settings[panel.data].error, null);
	});
}

test('clearing remote logs clears diagnostics and errors while preserving settings drafts', async () => {
	const settings = await service();
	settings.updateFieldPref('name', 'Keep draft');
	settings.serverLogs.file = { logs: 'private server diagnostic' };
	settings.llmDebugLog.file = { logs: 'private LLM diagnostic' };
	settings.serverLogs.error = 'Denied';
	settings.llmDebugLog.error = 'Denied';
	settings.clearRemoteLogs();
	assert.equal(settings.serverLogs.file, null);
	assert.equal(settings.llmDebugLog.file, null);
	assert.equal(settings.serverLogs.error, null);
	assert.equal(settings.llmDebugLog.error, null);
	assert.equal(settings.fieldPrefs.name, 'Keep draft');
});

test('every prompt draft mutation closes the old preview and one click loads the current draft', async () => {
	let calls = 0;
	const settings = await service({
		fieldPreferences: { getPromptPreview: async () => ({ prompt: `preview ${++calls}` }) },
	});
	for (const change of [
		() => settings.updateFieldPref('name', 'new instruction'),
		() => settings.resetSingleFieldPref('name'),
		() => settings.addCustomField(),
		() => settings.updateCustomFieldProp(0, 'name', 'Location'),
		() => settings.removeCustomField(0),
	]) {
		await settings.togglePromptPreview();
		assert.equal(settings.showPromptPreview, true);
		change();
		assert.equal(settings.promptPreview, null);
		assert.equal(settings.showPromptPreview, false);
		await settings.togglePromptPreview();
		assert.equal(settings.showPromptPreview, true);
		assert.equal(settings.promptPreview, `preview ${calls}`);
		await settings.togglePromptPreview();
	}
	assert.equal(calls, 6);
});

test('prompt responses for a previous draft cannot replace the current preview', async () => {
	const old = deferred();
	let calls = 0;
	const settings = await service({
		fieldPreferences: {
			getPromptPreview: () =>
				++calls === 1 ? old.promise : Promise.resolve({ prompt: 'current' }),
		},
	});
	const pending = settings.togglePromptPreview();
	settings.updateFieldPref('name', 'current');
	await settings.togglePromptPreview();
	old.resolve({ prompt: 'stale' });
	await pending;
	assert.equal(settings.promptPreview, 'current');
	assert.equal(settings.showPromptPreview, true);
	assert.equal(settings.isLoading.promptPreview, false);
});

test('saving settings invalidates the visible preview and one click reloads it', async () => {
	let calls = 0;
	const settings = await service({
		fieldPreferences: {
			getPromptPreview: async () => ({ prompt: `preview ${++calls}` }),
			update: async (preferences) => preferences,
		},
		customFields: { update: async (fields) => fields },
	});
	await settings.togglePromptPreview();
	await settings.saveFieldPrefs();
	assert.equal(settings.saveState, 'success');
	assert.equal(settings.showPromptPreview, false);
	await settings.togglePromptPreview();
	assert.equal(settings.promptPreview, 'preview 2');
	assert.equal(settings.showPromptPreview, true);
});

test('unknown latest release never reports up to date', async () => {
	const settings = await service({
		getVersion: async () => ({ latest_version: null, update_available: false }),
	});
	await settings.checkForUpdates();
	assert.equal(settings.updateCheckDone, false);
	assert.match(settings.errors.updateCheck, /Unable to check for updates/);
});

test('scope changes abort downloads and discard snapshots and the browser buffer', async () => {
	const pending = deferred();
	let signal;
	let clears = 0;
	const settings = await service({
		clearLogBuffer() {
			clears++;
		},
		getMcpActivity: async () => ({ filename: 'mcp_2026-01-02.log', file_id: 'same', logs: 'old' }),
		downloadMcpActivity(file, current) {
			assert.equal(file.file_id, 'same');
			signal = current;
			return pending.promise;
		},
	});
	settings.frontendLogs = [{ message: 'old' }];
	settings.showFrontendLogs = true;
	await settings.mcpActivity.toggle();
	const save = settings.mcpActivity.download();
	settings.clearScopedLogs();
	assert.ok(signal.aborted);
	assert.equal(clears, 1);
	assert.equal(settings.showFrontendLogs, false);
	assert.deepEqual(settings.frontendLogs, []);
	pending.resolve();
	await save;
	assert.equal(settings.mcpActivity.file, null);
	assert.equal(settings.mcpActivity.downloading, false);
	settings.cleanup();
	assert.equal(clears, 1);
});

test('closing a single panel ignores a late response and leaves sibling panels open', async () => {
	const pending = deferred();
	const settings = await service({ getLogs: () => pending.promise });
	await settings.llmDebugLog.toggle();
	const first = settings.serverLogs.toggle();
	await settings.serverLogs.toggle();
	pending.resolve({ logs: 'old' });
	await first;
	assert.equal(settings.serverLogs.file, null);
	assert.equal(settings.llmDebugLog.open, true);
});

test('browser log exports and console only receive safe diagnostics', async (t) => {
	const source = await readFile(new URL('../../src/lib/utils/logger.ts', import.meta.url), 'utf8');
	const compiled = ts.transpile(source, {
		target: ts.ScriptTarget.ES2022,
		module: ts.ModuleKind.ES2022,
	});
	const { apiLogger, exportLogs, clearLogBuffer, setLogLevel } = await import(
		'data:text/javascript,' + encodeURIComponent(compiled)
	);
	const output = [];
	for (const level of ['info', 'error', 'debug', 'warn'])
		t.mock.method(console, level, (...args) => output.push(args));
	setLogLevel('TRACE');
	const error = Object.assign(
		new Error('PRIVATE_PROVIDER', { cause: new Error('PRIVATE_CAUSE') }),
		{ name: 'ApiError', status: 403, requestId: 'abc-123', data: 'PRIVATE_BODY' }
	);
	apiLogger.error('Operation failed', error);
	apiLogger.info('Upload', { description: 'PRIVATE_NAME' }, 'PRIVATE_TEXT');
	for (const label of [
		'Bearer PRIVATE_TOKEN',
		'api_key=PRIVATE_KEY',
		'X-HBC-Transfer: PRIVATE_TICKET',
		'data:image/jpeg;base64,PRIVATE_DATA',
		'https://example.invalid/PRIVATE_URL',
		'idempotency_key=PRIVATE_UUID',
	])
		apiLogger.debug(label);
	assert.ok(output.flat().every((value) => typeof value === 'string'));
	for (const value of [JSON.stringify(output), exportLogs()]) {
		assert.doesNotMatch(value, /PRIVATE_/);
		assert.match(value, /ApiError HTTP 403 request abc-123/);
	}
	clearLogBuffer();
	assert.deepEqual(JSON.parse(exportLogs()), []);
});
