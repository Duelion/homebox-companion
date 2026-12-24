import { expect, test } from './fixtures/test';
import { fieldPreferences } from './fixtures/data';
import { json } from './fixtures/api';

test('saving a default tag survives a reload', async ({ page, api }) => {
	let savedPreferences = fieldPreferences();
	const savedRequests: Record<string, unknown>[] = [];

	api.on('GET', '/api/tags', () => json([{ id: 'tag-toolbox', name: 'Toolbox' }]));
	api.on('GET', '/api/settings/field-preferences', () => json(savedPreferences));
	api.on('PUT', '/api/settings/field-preferences', (request) => {
		const values = request.postDataJSON() as Record<string, unknown>;
		savedRequests.push(values);
		savedPreferences = { ...fieldPreferences(), ...values };
		return json(savedPreferences);
	});
	api.on('PUT', '/api/settings/custom-fields', () => json([]));

	await page.goto('/settings');
	await page.getByRole('button', { name: 'General Settings' }).click();
	await page.getByLabel('Default Tag').selectOption('tag-toolbox');
	await page.getByRole('button', { name: 'Save' }).click();
	await expect(page.getByRole('button', { name: 'Saved!' })).toBeVisible();

	expect(savedRequests).toEqual([expect.objectContaining({ default_tag_id: 'tag-toolbox' })]);
	await page.reload();
	await page.getByRole('button', { name: 'General Settings' }).click();
	await expect(page.getByLabel('Default Tag')).toHaveValue('tag-toolbox');
});

test('the Workers AI Gemma option is saved and restored with the profile', async ({
	page,
	api,
}) => {
	let profile = {
		name: 'Workers AI',
		model: 'openai/@cf/google/gemma-4-26b-a4b-it',
		api_base:
			'https://api.cloudflare.com/client/v4/accounts/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/ai/v1',
		has_api_key: true,
		status: 'primary',
		advanced: {},
	};
	api.on('GET', '/api/llm/profiles', () => json({ profiles: [profile] }));
	api.on('PUT', '/api/llm/profiles/Workers%20AI', (request) => {
		const changes = request.postDataJSON();
		expect(JSON.parse(changes.advanced_json)).toEqual({
			chat_template_kwargs: { enable_thinking: false },
		});
		expect(changes.api_key).toBeUndefined();
		profile = { ...profile, advanced: JSON.parse(changes.advanced_json) };
		return json(profile);
	});

	await page.goto('/settings');
	const edit = page.getByRole('button', { name: 'Edit profile', exact: true });
	await edit.click();
	await expect(page.getByLabel('Reasoning effort', { exact: true })).toBeDisabled();
	await page.getByText('Advanced parameters', { exact: true }).click();
	await page.getByLabel('Add parameter').selectOption('chat_template_kwargs');
	await page.getByRole('dialog').getByRole('button', { name: 'Save', exact: true }).click();
	await expect(page.getByRole('dialog')).toBeHidden();
	await page.reload();
	await edit.click();
	await page.getByText(/Advanced parameters/).click();
	await expect(page.getByLabel('Advanced JSON')).toHaveValue(/enable_thinking/);
});

test('invalid JSON blocks saving and testing a draft and an advanced effort overrides the picker', async ({
	page,
	api,
}) => {
	api.on('GET', '/api/llm/profiles', () =>
		json({ profiles: [{ name: 'Primary', model: 'gpt-5-nano', status: 'primary' }] })
	);
	await page.goto('/settings');
	await page.getByRole('button', { name: 'Edit profile' }).click();
	const dialog = page.getByRole('dialog');
	await dialog.getByLabel('Reasoning effort', { exact: true }).selectOption('low');
	await dialog.getByText('Advanced parameters', { exact: true }).click();
	const editor = dialog.getByLabel('Advanced JSON');
	await editor.fill('{');
	await expect(dialog.getByText('Enter a valid JSON object')).toBeVisible();
	for (const name of ['Save', 'Test'])
		await expect(dialog.getByRole('button', { name, exact: true })).toBeDisabled();
	await editor.fill('{"reasoning_effort":"high"}');
	await expect(dialog.getByLabel('Reasoning effort', { exact: true })).toBeDisabled();
	await expect(dialog.getByText(/Valid settings/)).toBeVisible();
	await dialog.getByLabel('Preview operation').selectOption('JSON repair');
	await expect(dialog.getByText(/may include photos/)).toBeVisible();
	await dialog.getByRole('button', { name: 'Clear', exact: true }).click();
	await expect(dialog.getByLabel('Reasoning effort', { exact: true })).toBeEnabled();
});
