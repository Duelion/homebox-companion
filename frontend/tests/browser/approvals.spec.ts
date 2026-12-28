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
	await expect(dialog.getByText('7.50 per unit')).toBeVisible();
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
	api.on('GET', '/api/chat/approvals/price', () =>
		json({ approval_state: 'pending', success: false, error: 'Review and retry.' })
	);
	api.on('POST', '/api/chat/approve/price', (request) => {
		attempts.push(request.postDataJSON());
		if (attempts.length === 1) return json({ detail: 'Busy' }, 503);
		return json({
			success: true,
			confirmation: 'Album updated',
			data: {
				purchase_price: 18.94,
				quantity_change: { before: 8, saved: 7, unit_delta: -1 },
				notes: 'Unrelated private notes',
			},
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
	await expect(dialog.getByRole('alert')).toContainText('Review and retry.');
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

test('a lost approval response is recovered by reading status without a second POST', async ({
	page,
	api,
}) => {
	const approval = proposedCreate('replay', 'Desk');
	let writes = 0;
	api.on('POST', '/api/chat/approve/replay', () => {
		writes++;
		return json({ detail: 'Lost reply' }, 502);
	});
	api.on('GET', '/api/chat/approvals/replay', () =>
		json({ approval_state: 'consumed', success: true, confirmation: 'Desk added' })
	);
	await sendProposedCreate(page, api, approval);
	await page.getByRole('button', { name: 'Approve', exact: true }).click();
	await expect(page.getByText('Desk added')).toBeVisible();
	expect(writes).toBe(1);
});

test('bulk approval asks for deletion confirmation per target', async ({ page, api }) => {
	const approval = {
		id: 'remove',
		tool: 'delete_item',
		params: { item_id: 'lamp' },
		display_info: {
			target_name: 'Lamp',
			action_type: 'delete',
			destructive: true,
			summary: 'Check attached receipts.',
		},
		expires_at: null,
	};
	const writes: unknown[] = [];
	api.on('POST', '/api/chat/messages', () =>
		sse([
			{ event: 'text', data: { content: 'Review deletion.' } },
			{ event: 'approval_required', data: approval },
			{ event: 'done', data: {} },
		])
	);
	api.on('POST', '/api/chat/approve/remove', (request) => {
		writes.push(request.postDataJSON());
		return json({ approval_state: 'consumed', success: true, confirmation: 'Item deleted' });
	});
	await page.goto('/chat');
	await page.getByLabel('Chat message input').fill('Remove lamp');
	await page.getByRole('button', { name: 'Send message' }).click();
	await page.getByRole('button', { name: '1 action requires approval' }).press('Enter');
	await expect(page.getByText('Check attached receipts.')).toBeVisible();
	const all = page.getByRole('button', { name: 'Approve All' });
	page.once('dialog', (d) => d.dismiss());
	await all.click();
	expect(writes).toHaveLength(0);
	page.once('dialog', (d) => d.accept());
	await all.click();
	await expect(page.getByText('Item deleted')).toBeVisible();
	expect(writes).toEqual([{ confirm_delete: true }]);
});

test('status polling displays the checkpoint and never repeats an interrupted write', async ({
	page,
	api,
}) => {
	let writes = 0;
	let reads = 0;
	api.on('POST', '/api/chat/approve/interrupted', () => {
		writes++;
		return json({ detail: 'Disconnected' }, 502);
	});
	api.on('GET', '/api/chat/approvals/interrupted', () => {
		reads++;
		if (reads === 1) return json({ detail: 'Busy' }, 409);
		return json({
			approval_state: 'consumed',
			success: false,
			data: reads === 2 ? { status: 'in_progress' } : { status: 'outcome_unknown', id: 'known-id' },
		});
	});
	await sendProposedCreate(page, api, proposedCreate('interrupted', 'Desk'));
	await page.getByRole('button', { name: 'Approve', exact: true }).click();
	await expect(page.getByText(/known-id .*Verify Homebox. Do not repeat/)).toBeVisible();
	expect(writes).toBe(1);
	expect(reads).toBe(3);
});

test('null tag additions cannot hide replacement and private echoes stay out of storage', async ({
	page,
	api,
}) => {
	const proposal = {
		id: 'clear-tags',
		tool: 'update_item',
		params: { item_id: 'i', add_tag_ids: null, replace_tag_ids: [], notes: 'private-sentinel' },
		display_info: { item_name: 'Phone', action_type: 'update' },
		expires_at: null,
	};
	api.on('POST', '/api/chat/messages', () =>
		sse([
			{ event: 'text', data: { content: 'Echo private-sentinel' } },
			{ event: 'approval_required', data: proposal },
			{ event: 'done', data: {} },
		])
	);
	await page.goto('/chat');
	await page.getByLabel('Chat message input').fill('Save private-sentinel');
	await page.getByRole('button', { name: 'Send message' }).click();
	await page.getByRole('button', { name: '1 action requires approval' }).click();
	const dialog = page.getByRole('dialog');
	await expect(dialog).toContainText('Replace all tags.');
	await expect(dialog).not.toContainText('keep existing tags');
	const storage = await page.evaluate(() => JSON.stringify(localStorage));
	expect(storage).not.toContain('private-sentinel');
	expect(storage).toContain('[Private message]');
});

test('a deadline expires only its own idle card', async ({ page, api }) => {
	const start = new Date('2026-12-01T00:00:00Z');
	await page.clock.setFixedTime(start);
	const proposals = ['First', 'Second'].map((name, index) => ({
		...proposedCreate(name, name),
		expires_at: new Date(start.getTime() + 10000 + index * 60000).toISOString(),
	}));
	api.on('POST', '/api/chat/messages', () =>
		sse([
			...proposals.map((data) => ({ event: 'approval_required', data })),
			{ event: 'done', data: {} },
		])
	);
	await page.goto('/chat');
	await page.getByLabel('Chat message input').fill('Create two items');
	await page.getByRole('button', { name: 'Send message' }).click();
	const badge = page.getByRole('button', { name: /2 actions require approval/ });
	await expect(badge).toBeVisible();
	await page.clock.setFixedTime(new Date(start.getTime() + 15000));
	await badge.click();
	const dialog = page.getByRole('dialog');
	await expect(dialog).toContainText('Second');
	await expect(dialog).not.toContainText('First');
	await expect(dialog).toContainText('Expires in 55s');
});
