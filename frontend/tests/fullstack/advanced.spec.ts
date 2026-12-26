import { devices, expect, test } from '@playwright/test';

if (process.env.HBC_TEST_BROWSER === 'webkit') {
	test.use({ ...devices['iPhone 13'], browserName: 'webkit' });
}

test('advanced parameters protect managed fields and persist valid Gemma options', async ({
	page,
}) => {
	await page.goto('/settings');
	const edit = page.getByRole('button', { name: 'Edit profile', exact: true });
	await edit.click();
	const dialog = page.getByRole('dialog');
	await dialog.getByLabel('Model', { exact: true }).fill('openai/@cf/google/gemma-4-26b-a4b-it');
	await dialog.getByText('Advanced parameters', { exact: true }).click();
	const editor = dialog.getByLabel('Advanced JSON');
	const save = dialog.getByRole('button', { name: 'Save', exact: true });
	const check = dialog.getByRole('button', { name: 'Test', exact: true });
	const managed = [
		'api_key',
		'model',
		'api_base',
		'messages',
		'tools',
		'max_tokens',
		'response_format',
		'extra_body',
		'stream',
		'timeout',
	];
	const invalid = [
		'{',
		'[]',
		'{"seed":1,"seed":2}',
		'{"top_k":0}',
		'{"top_k":1.5}',
		'{"min_p":1.2}',
		'{"chat_template_kwargs":{"enable_thinking":"false"}}',
		'{"chat_template_kwargs":{"enable_thinking":false,"api_key":"dummy"}}',
		'{"chat_template_kwargs":{"enable_thinking":false},"reasoning_effort":"high"}',
		...managed.map((key) => JSON.stringify({ [key]: 1 })),
	];
	for (const raw of invalid) {
		await test.step('Reject ' + raw, async () => {
			// Adjacent inputs can produce identical errors. Wait for this draft's validation.
			const pending = page.waitForResponse(
				(r) =>
					r.url().endsWith('/api/llm/capabilities') &&
					r.request().postDataJSON().advanced_json === raw
			);
			await editor.fill(raw);
			const { error } = await (await pending).json();
			expect(error).toBeTruthy();
			await expect(dialog.getByRole('alert')).toContainText(error);
			await expect(save).toBeDisabled();
			await expect(check).toBeDisabled();
		});
	}
	const options = { chat_template_kwargs: { enable_thinking: false } };
	await editor.fill(JSON.stringify(options, null, 2));
	await expect(dialog.getByText(/Valid settings/)).toBeVisible();
	await expect(check).toBeEnabled();
	await save.click();
	await expect(dialog).toBeHidden();
	await page.reload();
	await edit.click();
	await dialog.getByText(/Advanced parameters/).click();
	await expect(editor).toHaveValue(/enable_thinking/);
	expect(JSON.parse(await editor.inputValue())).toEqual(options);
});
