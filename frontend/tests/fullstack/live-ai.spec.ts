import { expect, test, type Page } from '@playwright/test';

test.setTimeout(150_000);

async function ask(page: Page, question: string) {
	const response = page.waitForResponse(
		(r) => new URL(r.url()).pathname === '/api/chat/messages' && r.request().method() === 'POST'
	);
	await page.getByLabel('Chat message input').fill(question);
	await page.getByRole('button', { name: 'Send message' }).click();
	const stream = await response;
	expect(stream.ok()).toBe(true);
	const events = (await stream.text()).split(/\r?\n\r?\n/).map((block) => {
		const event = block.match(/^event: (.+)$/m)?.[1];
		const data = block.match(/^data: (.+)$/m)?.[1];
		return { event, data: data ? JSON.parse(data) : {} };
	});
	expect(events.some((e) => e.event === 'done')).toBe(true);
	expect(events.filter((e) => e.event === 'error')).toEqual([]);
	return events;
}

test('statistics and a contextual follow-up distinguish records from units', async ({ page }) => {
	await page.goto('/chat');
	await page.getByRole('button', { name: /How many inventory entries/ }).click();
	const starter = page.locator('.chat-bubble:not(.chat-bubble-user)').last();
	await expect(starter).toContainText(/\b(6|six)\b/i, { timeout: 45000 });
	await expect(starter).toContainText(/\b(11|eleven)\b/i);
	await expect(page.getByRole('button', { name: 'Stop generating' })).toBeHidden();
	const first = await ask(
		page,
		'How many records tagged Vinyl Records are missing a purchase price, out of how many records? Count records, not units. Give just the two counts as digits in the form X of Y.'
	);
	const answer = page.locator('.chat-bubble:not(.chat-bubble-user)').last();
	await expect(answer).toContainText(/\b2\s*(?:of|\/|out of)\s*4\b/i);
	const second = await ask(page, 'Which ones are missing a price? List their names only.');
	await expect(answer).toContainText('Amber Skyline');
	await expect(answer).toContainText('Indigo Tide');
	await expect(answer).not.toContainText(/Quartz Echo|Silver Dunes|Cobalt Screwdriver/);
	for (const turn of [first, second]) {
		const calls = turn.filter((e) => e.event === 'tool_start').map((e) => e.data);
		const statistics = calls.find((c) => c.tool === 'get_inventory_statistics');
		expect(statistics, JSON.stringify(calls)).toBeDefined();
		expect([statistics.params.tag_name, ...(statistics.params.tag_names ?? [])]).toContain(
			'Vinyl Records'
		);
		expect(turn.some((e) => e.event === 'approval_required')).toBe(false);
	}
});

test('a physical move requires consent and preserves the logical parent', async ({
	page,
	request,
}) => {
	const readItem = async () => {
		const response = await request.get(process.env.HBC_TEST_ITEM_URL!, {
			headers: { Authorization: 'Bearer ' + process.env.HBC_TEST_CONTROL },
			maxRedirects: 0,
		});
		expect(response.ok()).toBe(true);
		return response.json();
	};
	const before = await readItem();
	expect(before.locationId ?? null).toBeNull();
	await page.goto('/chat');
	const events = await ask(
		page,
		'Set the physical location of Cobalt Screwdriver to Workshop Annex. Keep its parent Copper Toolbox unchanged. Please propose only this update.'
	);
	const approvals = events.filter((e) => e.event === 'approval_required');
	expect(approvals).toHaveLength(1);
	expect(approvals[0].data).toMatchObject({
		tool: 'update_item',
		params: {
			item_id: process.env.HBC_TEST_ITEM,
			location_override_id: process.env.HBC_TEST_GARAGE,
		},
	});
	const badge = page.getByRole('button', { name: '1 action requires approval' });
	await badge.focus();
	await badge.press('Enter');
	await expect(page.getByRole('dialog')).toContainText('Cobalt Screwdriver');
	const pending = await readItem();
	expect(pending.locationId ?? null).toBeNull();
	expect(pending.parent.id).toBe(before.parent.id);
	const approval = page.waitForResponse(
		(r) => new URL(r.url()).pathname === '/api/chat/approve/' + approvals[0].data.id
	);
	await page.getByRole('button', { name: 'Approve', exact: true }).click();
	expect(await (await approval).json()).toMatchObject({ success: true });
	await expect(page.getByRole('dialog')).toBeHidden();
	expect(await readItem()).toMatchObject({
		locationId: process.env.HBC_TEST_GARAGE,
		parent: { id: before.parent.id },
	});
});
