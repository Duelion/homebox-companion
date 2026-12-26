import { test, expect } from '@playwright/test';

test('Chat applies saved inference options and requires explicit consent to send an existing key elsewhere', async ({
	page,
}) => {
	const dialog = page.getByRole('dialog');
	const save = dialog.getByRole('button', { name: 'Save', exact: true });
	const warning = dialog.getByText(/Reuse the API key from/);
	const edit = async () => {
		await page.goto('/settings');
		await page.getByRole('button', { name: 'Edit profile', exact: true }).click();
		await expect(dialog).toBeVisible();
	};
	const change = async (url: string) => {
		await dialog.getByLabel('API Base URL').fill(url);
		await save.click();
	};
	const chat = async (label: string, question = 'Hello') => {
		await expect(dialog).toBeHidden();
		await page.goto('/chat');
		const replies = page.locator('.chat-bubble:not(.chat-bubble-user)');
		await page.getByLabel('Chat message input').fill(question);
		const response = page.waitForResponse(
			(r) => new URL(r.url()).pathname === '/api/chat/messages'
		);
		await page.getByRole('button', { name: 'Send message' }).click();
		expect(await (await response).text()).toContain('Reply from ' + label);
		await expect(replies.last()).toContainText('Reply from ' + label);
	};
	await chat('source');
	await edit();
	await dialog.getByLabel('Reasoning effort', { exact: true }).selectOption('low');
	await dialog.getByText('Advanced parameters', { exact: true }).click();
	await dialog.getByLabel('Advanced JSON').fill('{"verbosity":"medium"}');
	await expect(dialog.getByText(/Valid settings/)).toBeVisible();
	await save.click();
	await chat('source');

	await edit();
	await change(process.env.HBC_TEST_BLOCKED!);
	await expect(dialog.getByText(/enter a new key or explicitly clear/i)).toBeVisible();
	await expect(warning).toBeHidden();
	await change(process.env.HBC_TEST_TRUSTED!);
	await expect(warning).toContainText(process.env.HBC_TEST_TRUSTED!);
	await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
	await expect(warning).toBeHidden();
	// Reopen the persisted profile so Cancel cannot silently redirect subsequent chats.
	await edit();
	await expect(dialog.getByLabel('API Base URL')).toHaveValue(process.env.HBC_TEST_SOURCE!);
	await change(process.env.HBC_TEST_TRUSTED!);
	await expect(warning).toBeVisible();
	await dialog.getByRole('button', { name: 'Continue', exact: true }).click();
	await chat('trusted');

	await edit();
	await change(process.env.HBC_TEST_SOURCE!);
	await expect(warning).toBeVisible();
	await dialog.getByRole('button', { name: 'Clear API key', exact: true }).click();
	await expect(dialog.getByRole('checkbox', { name: /Clear API key/ })).toBeChecked();
	await save.click();
	await chat('source');

	await page.goto('/settings');
	await page.getByRole('button', { name: 'Add', exact: true }).click();
	await dialog.getByLabel('Name', { exact: true }).fill('Backup');
	await dialog.getByLabel('Model', { exact: true }).fill('gpt-5-nano');
	await dialog.getByLabel('API Key', { exact: true }).fill('fallback-only');
	await dialog.getByLabel('API Base URL').fill(process.env.HBC_TEST_TRUSTED!);
	await dialog.getByLabel('Status', { exact: true }).selectOption('fallback');
	await save.click();
	await chat('trusted', 'Check failover');
});
