import type { Page } from '@playwright/test';
import { expect, test } from './fixtures/test';
import { json } from './fixtures/api';
import { config } from './fixtures/data';

function logPanel(page: Page, title: string) {
	// Panels have their own disclosure button but no named region.
	return page.locator('div:has(> button[aria-expanded])').filter({
		has: page.getByRole('heading', { name: title, exact: true }),
	});
}

function diagnostic(path: string, content: string) {
	return content && path.endsWith('/llm-debug')
		? JSON.stringify({
				timestamp: '2026-12-28T08:20:10Z',
				interaction: 'vision_completion',
				error_type: content,
			})
		: content;
}

for (const logs of [
	{ title: 'Application Logs', toggle: 'Show Server Logs', path: '/api/logs' },
	{ title: 'LLM Debug Log', toggle: 'Show LLM Debug Log', path: '/api/logs/llm-debug' },
]) {
	test(`${logs.title} exposes initial errors, retains diagnostics on refresh errors, and recovers`, async ({
		page,
		api,
	}) => {
		let fail = true;
		let content = 'Initial diagnostic';
		api.on('GET', logs.path, (request) => {
			expect(request.headers()['x-companion-log-token']).toBeUndefined();
			return fail
				? json({ detail: 'Log service unavailable' }, 503)
				: json({
						logs: diagnostic(logs.path, content),
						filename: 'test.log',
						total_lines: 1,
						truncated: false,
					});
		});
		await page.goto('/settings');
		await page.getByRole('button', { name: 'View Logs', exact: true }).click();
		const panel = logPanel(page, logs.title);
		await panel.getByRole('button', { name: logs.toggle, exact: true }).click();
		await expect(panel.getByRole('alert')).toContainText('Log service unavailable');
		fail = false;
		await panel.getByRole('button', { name: 'Retry', exact: true }).click();
		await expect(panel.getByText('Initial diagnostic', { exact: true })).toBeVisible();
		await expect(panel.getByRole('alert')).toHaveCount(0);
		fail = true;
		await panel.getByRole('button', { name: 'Refresh', exact: true }).click();
		await expect(panel.getByRole('alert')).toBeVisible();
		await expect(panel.getByText('Initial diagnostic', { exact: true })).toBeVisible();
		fail = false;
		content = 'Recovered diagnostic';
		await panel.getByRole('button', { name: 'Retry', exact: true }).click();
		await expect(panel.getByText('Recovered diagnostic', { exact: true })).toBeVisible();
		await expect(panel.getByRole('alert')).toHaveCount(0);
		api.on('GET', `${logs.path}/download`, (request) => {
			expect(request.headers()['x-companion-log-token']).toBeUndefined();
			return { status: 200, contentType: 'text/plain', body: content };
		});
		const download = page.waitForEvent('download');
		await panel.getByRole('button', { name: 'Download', exact: true }).click();
		expect((await download).suggestedFilename()).toBe('test.log');
	});

	test(`${logs.title} can refresh an empty result`, async ({ page, api }) => {
		let content = '';
		api.on('GET', logs.path, () =>
			json({
				logs: diagnostic(logs.path, content),
				filename: null,
				total_lines: content ? 1 : 0,
				truncated: false,
			})
		);
		await page.goto('/settings');
		await page.getByRole('button', { name: 'View Logs', exact: true }).click();
		const panel = logPanel(page, logs.title);
		await panel.getByRole('button', { name: logs.toggle, exact: true }).click();
		await expect(
			panel.getByText(/^No (server logs available|LLM debug log files found)\.$/)
		).toBeVisible();
		content = 'New diagnostic';
		await panel.getByRole('button', { name: 'Refresh', exact: true }).click();
		await expect(panel.getByText('New diagnostic', { exact: true })).toBeVisible();
	});
}

test('prompt previews reload the current draft with one click after edits, reset, custom removal, and save', async ({
	page,
	api,
}) => {
	const previews: Record<string, unknown>[] = [];
	api.on('GET', '/api/settings/custom-fields', () =>
		json([{ name: 'Condition', ai_instruction: 'Describe wear' }])
	);
	api.on('POST', '/api/settings/prompt-preview', (request) => {
		previews.push(request.postDataJSON() as Record<string, unknown>);
		return json({ prompt: `Current preview ${previews.length}` });
	});
	api.on('PUT', '/api/settings/field-preferences', (request) => json(request.postDataJSON()));
	api.on('PUT', '/api/settings/custom-fields', (request) => json(request.postDataJSON()));
	await page.goto('/settings');
	const preview = page.getByRole('button', { name: 'Preview AI Prompt' });
	const openPreview = async (count: number) => {
		await preview.click();
		await expect(page.getByText(`Current preview ${count}`, { exact: true })).toBeVisible();
		expect(previews).toHaveLength(count);
	};
	await openPreview(1);
	await page.getByRole('button', { name: 'General Settings' }).click();
	await page.getByLabel('Output Language', { exact: true }).fill('Spanish');
	await openPreview(2);
	expect(previews[1].field_preferences).toEqual({ output_language: 'Spanish' });
	await page.getByRole('button', { name: 'Reset to default' }).click();
	await openPreview(3);
	expect(previews[2].field_preferences).toEqual({});
	await page.getByRole('button', { name: 'Custom Fields', exact: true }).click();
	await page.getByRole('button', { name: 'Remove field' }).click();
	await openPreview(4);
	expect(previews[3].custom_fields).toEqual([]);
	await page.getByRole('button', { name: 'Save', exact: true }).click();
	await expect(page.getByRole('button', { name: 'Saved!' })).toBeVisible();
	await openPreview(5);
});

test('an unavailable latest release is visible and can be checked again', async ({ page, api }) => {
	let latest: string | null = null;
	api.on('GET', '/api/version', () =>
		json({ version: 'test', latest_version: latest, update_available: false })
	);
	await page.goto('/settings');
	await page.getByRole('button', { name: 'Check', exact: true }).click();
	await expect(page.getByText('Unable to check for updates. Please try again.')).toBeVisible();
	await expect(page.getByText('Up to date', { exact: true })).toHaveCount(0);
	latest = 'test';
	await page.getByRole('button', { name: 'Check', exact: true }).click();
	await expect(page.getByText('Up to date', { exact: true })).toBeVisible();
});

test('remote diagnostics are cleared on collection changes and teardown', async ({ page, api }) => {
	api.on('GET', '/api/logs', () =>
		json({ logs: 'Session diagnostic', filename: 'test.log', total_lines: 1, truncated: false })
	);
	await page.goto('/settings');
	await page.getByRole('button', { name: 'View Logs', exact: true }).click();
	await expect(page.getByLabel('Server log access key', { exact: true })).toHaveCount(0);
	await page.getByRole('button', { name: 'Show Server Logs', exact: true }).click();
	await expect(page.getByText('Session diagnostic', { exact: true })).toBeVisible();
	await page.getByRole('button', { name: /Personal/ }).click();
	await page.getByRole('option', { name: /Shared/ }).click();
	await expect(page.getByText('Session diagnostic', { exact: true })).toHaveCount(0);
	await page.getByRole('button', { name: 'Show Server Logs', exact: true }).click();
	await expect(page.getByText('Session diagnostic', { exact: true })).toBeVisible();
	await page.getByRole('link', { name: 'Scan', exact: true }).click();
	await page.locator('a[href="/settings"]:visible').click();
	await page.getByRole('button', { name: 'View Logs', exact: true }).click();
	await expect(page.getByText('Session diagnostic', { exact: true })).toHaveCount(0);
	expect(api.requests.some((request) => request.headers()['x-companion-log-token'])).toBe(false);
});

test('MCP Activity filters, expands, refreshes and downloads the complete log @cross-browser', async ({
	page,
	api,
}) => {
	const read = {
		timestamp: '2026-12-28T08:20:10Z',
		endpoint: '/mcp/read-only',
		action: 'read',
		tool: 'list_items',
		result: 'ok',
		duration_ms: 28,
		upstream_calls: 2,
	};
	const write = {
		...read,
		endpoint: '/mcp/read-write',
		tool: 'delete_location',
		action: 'delete',
		result: 'outcome_unknown',
		receipt_ref: '1e439c6f2fe9789b',
		replay: true,
	};
	const logs = [JSON.stringify(read), JSON.stringify(write), '{'].join('\n');
	const filename = 'mcp_2026-12-28.log';
	let state = 'empty';
	api.on('GET', '/api/logs/mcp', () =>
		state === 'error'
			? json({ detail: 'Log service unavailable' }, 503)
			: json({ logs: state === 'empty' ? '' : logs, filename, total_lines: 3, truncated: false })
	);
	await page.goto('/settings');
	await page.getByRole('button', { name: 'View Logs', exact: true }).click();
	const panel = logPanel(page, 'MCP Activity');
	const toggle = panel.getByRole('button', { name: /MCP Activity/ });
	await toggle.focus();
	await toggle.press('Enter');
	await expect(panel.getByText('No MCP activity recorded yet.')).toBeVisible();
	await expect(toggle).toBeFocused();
	state = 'loaded';
	await panel.getByRole('button', { name: 'Refresh' }).click();
	await expect(panel.locator('summary').first()).toContainText('delete_location');
	await expect(panel.getByText(/1 unreadable/)).toBeVisible();
	await expect
		.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))
		.toBeTruthy();
	for (const [name, value] of [
		['Tool', 'delete_location'],
		['Endpoint', '/mcp/read-write'],
		['Result', 'outcome_unknown'],
		['Action', 'delete'],
	]) {
		await panel.getByRole('combobox', { name, exact: true }).selectOption(value);
		await expect(panel.locator('summary')).toHaveCount(1);
		await panel.getByRole('button', { name: 'Clear filters' }).click();
		await expect(panel.locator('summary')).toHaveCount(2);
		await expect(panel.locator('select option:checked')).toHaveText(['All', 'All', 'All', 'All']);
	}
	await panel.getByRole('combobox', { name: 'Action', exact: true }).selectOption('delete');
	await panel.locator('summary').click();
	await expect(panel.locator('code')).toHaveText(write.receipt_ref);
	await panel.getByRole('button', { name: 'View fullscreen' }).click();
	await expect(page.getByRole('dialog').locator('summary')).toHaveCount(1);
	await page.keyboard.press('Escape');
	state = 'error';
	await panel.getByRole('button', { name: 'Refresh' }).click();
	await expect(panel.getByRole('alert')).toContainText('Log service unavailable');
	await expect(panel.locator('summary')).toContainText('delete_location');
	api.on('GET', '/api/logs/mcp/download', (request) => {
		expect(new URL(request.url()).searchParams.get('date')).toBe('2026-12-28');
		return { status: 200, contentType: 'application/x-ndjson', body: logs };
	});
	const download = page.waitForEvent('download');
	await panel.getByRole('button', { name: 'Download' }).click();
	expect((await download).suggestedFilename()).toBe(filename);
	await expect(panel.getByRole('alert')).toContainText('Log service unavailable');
});

test('LLM activity renders metadata first, filters locally and detects rotation @cross-browser', async ({
	page,
	api,
}) => {
	const event = {
		timestamp: '2026-12-28T13:00:00Z',
		model: 'test-model',
		latency_ms: 13,
		total_tokens: 31,
		request_id: 'req-123',
		interaction: 'vision_completion',
		response: { content: 'PRIVATE_PROMPT' },
	};
	const failure = {
		...event,
		interaction: 'vision_repair',
		error_type: 'TimeoutError',
		response: {},
	};
	const logs = [
		JSON.stringify(event),
		'<em>legacy line</em>',
		JSON.stringify(failure),
		'{"response":"PRIVATE_PARTIAL',
	].join('\n');
	api.on('GET', '/api/logs/llm-debug', (request) => {
		expect(new URL(request.url()).searchParams.get('view')).toBe('tail');
		return json({
			logs,
			filename: 'llm_debug_2026-12-28.log',
			file_id: 'same-file',
			truncated: true,
			total_lines: null,
		});
	});
	await page.goto('/settings');
	await page.getByRole('button', { name: 'View Logs', exact: true }).click();
	const panel = logPanel(page, 'LLM Debug Log');
	await panel.getByRole('button', { name: 'Show LLM Debug Log' }).click();
	await expect(panel.locator('summary').first()).toContainText('TimeoutError');
	await expect(panel.getByText('PRIVATE_PROMPT', { exact: false })).toHaveCount(0);
	await expect(panel.getByText(/Vision logging status is unknown/)).toBeVisible();
	await expect(panel.getByText(/PRIVATE_PARTIAL|legacy line/)).toHaveCount(0);
	const reveal = panel.getByRole('button', { name: 'Show unreadable lines' });
	await reveal.click();
	await expect(panel.getByText('<em>legacy line</em>')).toBeVisible();
	await expect(panel.getByText(/PRIVATE_PARTIAL/)).toBeVisible();
	await panel.getByRole('button', { name: 'Refresh' }).click();
	await expect(reveal).toBeVisible();
	await expect(panel.getByText(/PRIVATE_PARTIAL|legacy line/)).toHaveCount(0);
	await expect(panel.getByText(/limited preview/)).toBeVisible();
	await panel
		.getByRole('combobox', { name: 'Interaction', exact: true })
		.selectOption('vision_completion');
	await expect(panel.locator('summary')).toContainText('31 tokens');
	await expect(panel.locator('summary')).toContainText('Request req-123');
	await panel.locator('summary').click();
	await expect(panel.getByText(/PRIVATE_PROMPT/)).toBeVisible();
	api.on('GET', '/api/logs/llm-debug/download', (request) => {
		const params = new URL(request.url()).searchParams;
		expect(params.get('date')).toBe('2026-12-28');
		expect(params.get('file_id')).toBe('same-file');
		return json({ detail: 'rotated' }, 409);
	});
	await panel.getByRole('button', { name: 'Download' }).click();
	await expect(panel.getByRole('alert')).toContainText('rotated');
});

test('vision logging warning survives an unavailable version service', async ({ page, api }) => {
	api.on('GET', '/api/config', () => json({ ...config(), log_llm_content: true }));
	api.on('GET', '/api/version', () => json({ detail: 'Unavailable' }, 503));
	await page.goto('/settings');
	await page.getByRole('button', { name: 'View Logs', exact: true }).click();
	await expect(page.getByText(/Vision text logging is on/)).toBeVisible();
});

test('fullscreen logs show download failures, stale previews and empty recovery @cross-browser', async ({
	page,
	api,
}) => {
	let state = 'loaded';
	let status = 409;
	api.on('GET', '/api/logs', () =>
		state === 'error'
			? json({ detail: 'Log service unavailable' }, 503)
			: json({
					logs: state === 'loaded' ? 'Cached entry' : '',
					filename: 'test.log',
					total_lines: state === 'loaded' ? 1 : 0,
					truncated: false,
				})
	);
	api.on('GET', '/api/logs/download', () => json({ detail: 'Unavailable' }, status));
	await page.goto('/settings');
	await page.getByRole('button', { name: 'View Logs', exact: true }).click();
	await page.getByRole('button', { name: 'Show Server Logs' }).click();
	await page.getByRole('button', { name: 'View fullscreen' }).click();
	const dialog = page.getByRole('dialog');
	const download = dialog.getByRole('button', { name: 'Download' });
	await download.click();
	await expect(dialog.getByRole('alert')).toContainText('rotated');
	status = 404;
	await download.click();
	await expect(dialog.getByRole('alert')).toContainText('no longer available');
	state = 'error';
	await dialog.getByRole('button', { name: 'Refresh' }).click();
	await expect(dialog.getByRole('alert')).toContainText('Log service unavailable');
	await expect(dialog.getByText('Cached entry')).toBeVisible();
	state = 'empty';
	await dialog.getByRole('button', { name: 'Retry' }).click();
	await expect(dialog.getByText('No server logs available.')).toBeVisible();
	await expect(dialog.getByRole('alert')).toHaveCount(0);
	await expect(dialog.getByText('Cached entry')).toHaveCount(0);
});

test('an unavailable custom field list cannot be overwritten by a language edit', async ({
	page,
	api,
}) => {
	const writes: string[] = [];
	api.on('GET', '/api/settings/custom-fields', () => json({ detail: 'Fields unavailable' }, 500));
	api.on('PUT', '/api/settings/custom-fields', () => {
		writes.push('fields');
		return json([]);
	});
	api.on('PUT', '/api/settings/field-preferences', (r) => {
		writes.push('prefs');
		return json(r.postDataJSON());
	});
	await page.goto('/settings');
	await expect(page.getByText('Fields unavailable')).toBeVisible();
	await page.getByRole('button', { name: 'General Settings' }).click();
	await page.getByLabel('Output Language', { exact: true }).fill('Spanish');
	await page.getByRole('button', { name: 'Save', exact: true }).click();
	await expect(page.getByRole('button', { name: 'Saved!' })).toBeVisible();
	expect(writes).toEqual(['prefs']);
	await expect(page.getByText('Retry loading preferences')).toBeVisible();
});
test('saving blocks late edits and leaving clears the saved badge', async ({ page, api }) => {
	const gate = api.gate();
	api.on('PUT', '/api/settings/field-preferences', async (r) => {
		await gate.promise;
		return json(r.postDataJSON());
	});
	await page.goto('/settings');
	await page.getByRole('button', { name: 'General Settings' }).click();
	const input = page.getByLabel('Output Language', { exact: true });
	await input.fill('Spanish');
	const save = page.getByRole('button', { name: 'Save', exact: true });
	await save.click();
	await expect(input).toBeDisabled();
	gate.release();
	await expect(page.getByRole('button', { name: 'Saved!' })).toBeVisible();
	await page.getByRole('link', { name: 'Chat', exact: true }).first().click();
	await expect(page).toHaveURL(/chat$/);
	await page.getByRole('link', { name: 'Settings', exact: true }).first().click();
	await input.fill('Italian');
	await expect(save).toBeEnabled();
});
