import { expect, test } from './fixtures/test';
import { json, sse, type MockApi } from './fixtures/api';
import type { Page } from '@playwright/test';

const proposedCreate = (id: string, itemName: string) => ({
	id,
	tool: 'create_item',
	params: { name: itemName, location_id: 'loc-1', quantity: 1 },
	display_info: { item_name: itemName, location: 'Storage', action_type: 'create' as const },
	expires_at: null,
});

async function sendProposedCreate(
	page: Page,
	api: MockApi,
	approval: ReturnType<typeof proposedCreate>
) {
	api.on('POST', '/api/chat/messages', () =>
		sse([
			{ event: 'text', data: { content: `I can add ${approval.params.name}.` } },
			{ event: 'approval_required', data: approval },
			{ event: 'done', data: {} },
		])
	);

	await page.goto('/chat');
	await page.getByLabel('Chat message input').fill(`Add ${approval.params.name}`);
	await page.getByRole('button', { name: 'Send message' }).click();
	const approvalButton = page.getByRole('button', { name: '1 action requires approval' });
	await approvalButton.focus();
	await approvalButton.press('Enter');
	await expect(page.getByRole('heading', { name: '1 Action Requires Approval' })).toBeVisible();
}

test('approving a proposed item creates it once', async ({ page, api }) => {
	const approval = proposedCreate('approval-desk-lamp', 'Desk Lamp');
	const createdItems: string[] = [];

	api.on('POST', `/api/chat/approve/${approval.id}`, () => {
		createdItems.push(approval.params.name);
		return json({ success: true, confirmation: 'Desk Lamp added' });
	});

	await sendProposedCreate(page, api, approval);
	await page.getByRole('button', { name: 'Approve', exact: true }).click();

	await expect(page.getByText('Desk Lamp added')).toBeVisible();
	expect(createdItems).toEqual(['Desk Lamp']);
	expect(
		api.requests.filter(
			(request) => new URL(request.url()).pathname === `/api/chat/approve/${approval.id}`
		)
	).toHaveLength(1);
});

test('creating an item submits a converted per-unit price', async ({ page, api }) => {
	const proposal = proposedCreate('hinges', 'Hinges');
	proposal.params.quantity = 2;
	let submitted: unknown;
	api.on('POST', '/api/chat/approve/hinges', (request) => {
		submitted = request.postDataJSON();
		return json({ success: true, confirmation: 'Hinges created' });
	});
	await sendProposedCreate(page, api, proposal);
	const dialog = page.getByRole('dialog');
	await dialog.getByRole('button', { name: 'Edit', exact: true }).click();
	await dialog.getByText('Extended Fields', { exact: true }).click();
	await dialog.getByLabel('Purchase Price', { exact: true }).fill('15');
	await dialog.getByRole('button', { name: /as the total for 2 instead/ }).click();
	await dialog.getByRole('button', { name: 'Approve All' }).click();
	await expect(page.getByText('Hinges created')).toBeVisible();
	expect(submitted).toEqual({ parameters: { purchase_price: 7.5 } });
});

test('rejecting a proposed item leaves it uncreated', async ({ page, api }) => {
	const approval = proposedCreate('approval-backup-battery', 'Backup Battery');
	const createdItems: string[] = [];
	const rejectedItems: string[] = [];

	api.on('POST', `/api/chat/approve/${approval.id}`, () => {
		createdItems.push(approval.params.name);
		return json({ success: true });
	});
	api.on('POST', `/api/chat/reject/${approval.id}`, () => {
		rejectedItems.push(approval.params.name);
		return json({ success: true, message: 'Action rejected' });
	});

	await sendProposedCreate(page, api, approval);
	await page.getByRole('button', { name: 'Reject', exact: true }).click();

	await expect(
		page.getByRole('paragraph').filter({ hasText: 'Change rejected · Backup Battery' })
	).toBeVisible();
	expect(rejectedItems).toEqual(['Backup Battery']);
	expect(createdItems).toEqual([]);
	expect(
		api.requests.filter(
			(request) => new URL(request.url()).pathname === `/api/chat/reject/${approval.id}`
		)
	).toHaveLength(1);
});

for (const selected of ['loc-1', '']) {
	test(`physical location override approval submits edited selector ${selected || 'blank as null'}`, async ({
		page,
		api,
	}) => {
		const approval = {
			id: 'override-approval',
			tool: 'update_item',
			params: { item_id: 'camera', location_override_id: 'original-room' },
			display_info: { item_name: 'Camera', action_type: 'update' },
			expires_at: null,
		};
		let submitted: unknown;
		api.on('POST', '/api/chat/messages', () =>
			sse([
				{ event: 'approval_required', data: approval },
				{ event: 'done', data: {} },
			])
		);
		api.on('POST', '/api/chat/approve/override-approval', (request) => {
			submitted = request.postDataJSON();
			return json({ success: true, confirmation: 'Camera updated' });
		});
		await page.goto('/chat');
		await page.getByLabel('Chat message input').fill('Change camera physical location');
		await page.getByRole('button', { name: 'Send message' }).click();
		const approvalButton = page.getByRole('button', { name: '1 action requires approval' });
		await approvalButton.focus();
		await approvalButton.press('Enter');
		await page.getByRole('button', { name: 'Edit', exact: true }).click();
		await page.getByLabel('Physical location override', { exact: true }).selectOption(selected);
		await expect(
			page.getByText('Keeps the parent item; changes this item’s physical location.')
		).toBeVisible();
		if (!selected) {
			await page.getByRole('button', { name: 'Edit', exact: true }).click();
			await expect(page.getByRole('dialog')).toContainText('Keep current override');
		}
		await page.getByRole('button', { name: 'Approve with your changes', exact: true }).click();
		await expect(page.getByText('Camera updated')).toBeVisible();
		expect(submitted).toEqual({ parameters: { location_override_id: selected || null } });
	});
}

test('override approval preserves proposal while locations load and can retry a failure', async ({
	page,
	api,
}) => {
	const gate = api.gate();
	let attempts = 0;
	api.on('GET', '/api/locations/tree', async () => {
		attempts++;
		if (attempts === 1) {
			await gate.promise;
			return json({ detail: 'Unavailable' }, 503);
		}
		return json([{ id: 'loc-1', name: 'Storage', children: [] }]);
	});
	api.on('POST', '/api/chat/messages', () =>
		sse([
			{
				event: 'approval_required',
				data: {
					id: 'loading-override',
					tool: 'update_item',
					params: { item_id: 'camera', location_override_id: 'original-room' },
					display_info: { item_name: 'Camera', action_type: 'update' },
					expires_at: null,
				},
			},
			{ event: 'done', data: {} },
		])
	);
	await page.goto('/chat');
	await page.getByLabel('Chat message input').fill('Change camera physical location');
	await page.getByRole('button', { name: 'Send message' }).click();
	const approvalButton = page.getByRole('button', { name: '1 action requires approval' });
	await approvalButton.focus();
	await approvalButton.press('Enter');
	await page.getByRole('button', { name: 'Edit', exact: true }).click();
	const selector = page.getByLabel('Physical location override', { exact: true });
	await expect(page.getByRole('status').filter({ hasText: 'Loading locations' })).toBeVisible();
	await expect(selector).toHaveValue('original-room');
	gate.release();
	await expect(
		page.getByRole('alert').filter({ hasText: 'Could not load locations.' })
	).toBeVisible();
	await expect(selector).toHaveValue('original-room');
	await page.getByRole('button', { name: 'Retry loading locations' }).click();
	await selector.selectOption('loc-1');
	await expect(selector).toHaveValue('loc-1');
	await expect(page.getByText('Could not load locations.')).toHaveCount(0);
	expect(attempts).toBe(2);
});

test('price stays visible and edits survive collapse before approval @cross-browser', async ({
	page,
	api,
}) => {
	const approval = {
		id: 'price',
		tool: 'update_item',
		params: { item_id: 'album', quantity: 8, purchase_price: 18.75 },
		display_info: { item_name: 'Kind of Blue', action_type: 'update' },
		expires_at: null,
	};
	const attempts: unknown[] = [];
	api.on('POST', '/api/chat/messages', () =>
		sse([
			{ event: 'text', data: { content: 'I will set it to 18.75.' } },
			{ event: 'approval_required', data: approval },
			{ event: 'done', data: {} },
		])
	);
	api.on('POST', '/api/chat/approve/price', (request) => {
		attempts.push(request.postDataJSON());
		if (attempts.length === 1) return json({ detail: 'Busy' }, 503);
		return json({
			success: true,
			confirmation: 'Album updated',
			data: { purchasePrice: 18.94, notes: 'Unrelated private notes' },
		});
	});
	await page.goto('/chat');
	await page.getByLabel('Chat message input').fill('Update Kind of Blue');
	await page.getByRole('button', { name: 'Send message' }).click();
	await page.getByRole('button', { name: '1 action requires approval' }).press('Enter');
	const dialog = page.getByRole('dialog');
	await expect(dialog.getByText('18.75')).toBeVisible();
	await expect(dialog).toContainText('Quantity 8');
	const edit = dialog.getByRole('button', { name: 'Edit', exact: true });
	await edit.click();
	const price = dialog.getByLabel('New Purchase Price');
	const qty = dialog.getByLabel('New Quantity');
	await qty.fill('');
	await expect(dialog.getByRole('button', { name: 'Approve All' })).toBeDisabled();
	await qty.fill('7');
	await price.fill('');
	await expect(dialog.getByRole('button', { name: 'Approve All' })).toBeDisabled();
	await expect(dialog.getByRole('button', { name: 'Approve with your changes' })).toBeDisabled();
	await price.fill('0');
	await expect(dialog.getByText('0.00', { exact: true })).toBeVisible();
	await price.fill('18.95');
	await dialog.getByRole('button', { name: 'Close' }).click();
	await expect(dialog).toBeHidden();
	await page.getByRole('button', { name: '1 action requires approval' }).click();
	await expect(price).toHaveValue('18.95');
	await edit.click();
	await expect(dialog.getByText('18.95')).toBeVisible();
	await expect(dialog).toContainText('Quantity (edited) 7');
	await dialog.getByRole('button', { name: 'Approve with your changes' }).click();
	await expect.poll(() => attempts.length).toBe(1);
	await dialog.getByRole('button', { name: 'Close' }).click();
	await page.getByRole('button', { name: '1 action requires approval' }).click();
	await expect(dialog.getByText('18.95')).toBeVisible();
	await dialog.getByRole('button', { name: 'Approve All' }).click();
	await expect(page.getByText('Original proposal')).toBeVisible();
	await expect(page.getByText('Saved · Kind of Blue')).toBeVisible();
	await expect(page.getByText('Purchase price 18.94')).toBeVisible();
	await expect(page.getByText('Unrelated private notes')).toHaveCount(0);
	const edited = { parameters: { quantity: 7, purchase_price: 18.95 } };
	expect(attempts).toEqual([edited, edited]);
});

test('opening an older proposal immediately shows its remaining time', async ({ page, api }) => {
	const start = new Date('2026-12-01T00:00:00Z');
	await page.clock.setFixedTime(start);
	const approval = {
		...proposedCreate('timed', 'Lamp'),
		expires_at: new Date(start.getTime() + 300000).toISOString(),
	};
	api.on('POST', '/api/chat/messages', () =>
		sse([
			{ event: 'approval_required', data: approval },
			{ event: 'done', data: {} },
		])
	);
	await page.goto('/chat');
	await page.getByLabel('Chat message input').fill('Add Lamp');
	await page.getByRole('button', { name: 'Send message' }).click();
	const badge = page.getByRole('button', { name: '1 action requires approval' });
	await expect(badge).toBeVisible();
	await page.clock.setFixedTime(new Date(start.getTime() + 90000));
	await badge.click();
	const dialog = page.getByRole('dialog');
	await expect(dialog).toBeVisible();
	expect(await dialog.innerText()).toContain('Expires in 210s');
});
