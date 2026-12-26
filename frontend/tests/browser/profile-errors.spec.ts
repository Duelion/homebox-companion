import { expect, test } from './fixtures/test';
import { json } from './fixtures/api';

const primary = { name: 'Primary', model: 'gpt-5-nano', status: 'primary' };
const validation = 'Profiles must have exactly one primary and at most one fallback';

for (const variant of ['desktop', '@mobile'] as const) {
	test(`profile validation is visible in the dialog and can be retried ${variant}`, async ({
		page,
		api,
	}) => {
		api.on('GET', '/api/llm/profiles', () => json({ profiles: [primary] }));
		let saves = 0;
		api.on('PUT', '/api/llm/profiles/Primary', (request) => {
			saves++;
			const body = request.postDataJSON() as { status: string };
			return body.status === 'off'
				? json({ detail: validation, error_code: 'VALIDATION_ERROR' }, 400)
				: json(primary);
		});
		await page.goto('/settings');
		await page.getByRole('button', { name: 'Edit profile' }).click();
		const dialog = page.getByRole('dialog', { name: 'Edit Profile' });
		await dialog.getByLabel('Name', { exact: true }).fill('Kept name');
		await dialog.getByLabel('Status', { exact: true }).selectOption('off');
		await dialog.getByRole('button', { name: 'Save', exact: true }).click();
		await expect(dialog.getByRole('alert')).toHaveText(validation);
		await expect(dialog.getByRole('alert')).toBeInViewport();
		await expect(dialog.getByRole('alert')).toBeFocused();
		await expect(dialog.getByLabel('Name', { exact: true })).toHaveValue('Kept name');
		await expect(dialog.getByRole('button', { name: 'Save', exact: true })).toBeEnabled();
		await dialog.getByLabel('Status', { exact: true }).selectOption('primary');
		await dialog.getByRole('button', { name: 'Save', exact: true }).click();
		await expect(dialog).toBeHidden();
		expect(saves).toBe(2);
		await page.getByRole('button', { name: 'Edit profile' }).click();
		await expect(dialog.getByRole('alert')).toHaveCount(0);
	});
}

test('proxy query strings are caught before sending the profile and can be corrected @cross-browser', async ({
	page,
	api,
}) => {
	await page.goto('/settings');
	await page.getByRole('button', { name: 'Add', exact: true }).click();
	const dialog = page.getByRole('dialog', { name: 'New Profile' });
	await dialog.getByLabel('Name', { exact: true }).fill('Proxy');
	await dialog.getByLabel('Model', { exact: true }).fill('gpt-5-nano');
	const base = dialog.getByLabel(/API Base URL/);
	await base.fill('https://proxy.test/v1?route=private-example');
	await expect(dialog.getByRole('alert')).toContainText('without a query string');
	const save = dialog.getByRole('button', { name: 'Save', exact: true });
	await expect(save).toBeDisabled();
	await base.fill('https://proxy.test/v1');
	await expect(save).toBeEnabled();
	await expect(dialog.getByRole('alert')).toHaveCount(0);
	expect(api.requests.some((r) => r.postData()?.includes('private-example'))).toBe(false);
});

test('a rejected save cannot add an error or move focus in a reopened editor', async ({
	page,
	api,
}) => {
	const gate = api.gate();
	api.on('POST', '/api/llm/profiles', async () => {
		await gate.promise;
		return json({ detail: validation }, 400);
	});
	await page.goto('/settings');
	await page.getByRole('button', { name: 'Add', exact: true }).click();
	const dialog = page.getByRole('dialog', { name: 'New Profile' });
	await dialog.getByLabel('Name', { exact: true }).fill('Old');
	await dialog.getByLabel('Model', { exact: true }).fill('gpt-5-nano');
	await dialog.getByRole('button', { name: 'Save', exact: true }).click();
	await expect(dialog.getByRole('button', { name: 'Saving...' })).toBeVisible();
	await page.keyboard.press('Escape');
	await page.getByRole('button', { name: 'Add', exact: true }).click();
	await dialog.getByLabel('Name', { exact: true }).fill('New');
	const response = page.waitForResponse(
		(reply) => reply.url().endsWith('/api/llm/profiles') && reply.request().method() === 'POST'
	);
	gate.release();
	await response;
	await expect(dialog.getByLabel('Name', { exact: true })).toHaveValue('New');
	await expect(dialog.getByLabel('Name', { exact: true })).toBeFocused();
	await expect(dialog.getByRole('alert')).toHaveCount(0);
	await expect(dialog.getByRole('button', { name: 'Save', exact: true })).toBeEnabled();
});

test('a saved profile with a failed list refresh cannot be created twice by retry', async ({
	page,
	api,
}) => {
	let saved = false;
	api.on('GET', '/api/llm/profiles', () =>
		saved ? json({ detail: 'Refresh unavailable' }, 503) : json({ profiles: [] })
	);
	api.on('POST', '/api/llm/profiles', () => {
		saved = true;
		return json(primary);
	});
	await page.goto('/settings');
	await page.getByRole('button', { name: 'Add', exact: true }).click();
	const dialog = page.getByRole('dialog', { name: 'New Profile' });
	await dialog.getByLabel('Name', { exact: true }).fill('Primary');
	await dialog.getByLabel('Model', { exact: true }).fill('gpt-5-nano');
	await dialog.getByRole('button', { name: 'Save', exact: true }).click();
	await expect(dialog).toBeHidden();
	await expect(page.getByRole('alert')).toHaveText(
		'Profile saved, but the list could not be refreshed: Refresh unavailable'
	);
	expect(
		api.requests.filter(
			(request) => request.method() === 'POST' && request.url().endsWith('/api/llm/profiles')
		)
	).toHaveLength(1);
});

test('approved endpoint reuse is explicit and clear stays in the draft', async ({ page, api }) => {
	const row = {
		...primary,
		api_base: 'https://old.test',
		destination: 'openai|https://old.test:443',
		has_api_key: true,
	};
	api.on('GET', '/api/llm/profiles', () => json({ profiles: [row] }));
	api.on('POST', '/api/llm/profiles/Primary/test', (r) =>
		r.postDataJSON().reuse_from === row.destination
			? json({ success: true, message: 'Test succeeded' })
			: json({ detail: 'Confirm reuse of the API key' }, 409)
	);
	await page.goto('/settings');
	await page.getByRole('button', { name: 'Edit profile' }).click();
	const dialog = page.getByRole('dialog');
	await dialog.getByLabel(/API Base/).fill('https://new.test');
	const run = dialog.getByRole('button', { name: 'Test', exact: true });
	await run.click();
	await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
	await run.click();
	await dialog.getByRole('button', { name: 'Continue' }).click();
	await expect(dialog.getByText('Test succeeded')).toBeVisible();
	await run.click();
	await dialog.getByRole('button', { name: 'Clear API key' }).click();
	await expect(dialog.getByRole('checkbox', { name: /Clear API key/ })).toBeChecked();
	expect(api.requests.some((r) => r.method() === 'PUT')).toBe(false);
});

test('a new draft displays inherited origin and confirms before testing', async ({ page, api }) => {
	const from = 'openai|https://previous.test:443/v1';
	api.on('GET', '/api/llm/profiles', () => json({ profiles: [primary] }));
	api.on('POST', '/api/llm/test-draft', (r) =>
		r.postDataJSON().reuse_from === from
			? json({ success: true, message: 'Test succeeded' })
			: json({ detail: 'Confirm reuse of the API key for the changed endpoint from ' + from }, 409)
	);
	await page.goto('/settings');
	await page.getByRole('button', { name: 'Add', exact: true }).click();
	const dialog = page.getByRole('dialog', { name: 'New Profile' });
	await dialog.getByLabel('Name', { exact: true }).fill('New');
	await dialog.getByLabel('Model', { exact: true }).fill('gpt-5-nano');
	await dialog.getByLabel(/API Base/).fill('https://new.test/v1');
	await dialog.getByRole('button', { name: 'Test', exact: true }).click();
	await expect(dialog.getByRole('alert')).toContainText(from);
	await dialog.getByRole('button', { name: 'Continue' }).click();
	await expect(dialog.getByText('Test succeeded')).toBeVisible();
});
