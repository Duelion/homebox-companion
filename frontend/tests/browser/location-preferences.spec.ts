import { expect, test } from './fixtures/test';
import { json } from './fixtures/api';
import { location } from './fixtures/data';

test('only explicit calculation loads recursive counts', async ({ page, api }) => {
	api.on('GET', '/api/locations', () => json([{ ...location(), itemCount: 1.5 }]));
	api.on('GET', '/api/locations/tree', (request) =>
		json([
			request.url().includes('include_item_totals')
				? { ...location(), totalItemQuantity: 65, totalItemCount: 6 }
				: location(),
		])
	);
	await page.goto('/location');
	await expect(page.getByText('1.5 direct units')).toBeVisible();
	await page.getByRole('button', { name: 'Calculate recursive totals' }).click();
	await expect(page.getByText('6 items · 65 units')).toBeVisible();
	await page.getByPlaceholder('Search all locations...').fill('Storage');
	await expect(page.getByText('6 items · 65 units')).toBeVisible();
	await page.getByRole('button', { name: 'Show direct quantities' }).click();
	await expect(page.getByText('1.5 direct units')).toBeVisible();
	expect(api.requests.filter((r) => r.url().includes('include_item_totals'))).toHaveLength(1);
});

test('failed totals retain direct counts', async ({ page, api }) => {
	api.on('GET', '/api/locations', () => json([{ id: 'loc-1', name: 'Storage' }]));
	await page.goto('/location');
	await page.getByRole('button', { name: 'Calculate recursive totals' }).click();
	await expect(page.getByText('Recursive totals unavailable')).toBeVisible();
	await expect(page.getByText('0 direct units')).toBeVisible();
});

test('the default location view avoids requesting totals', async ({ page, api }) => {
	await page.goto('/location');
	await expect(page.getByRole('button', { name: /Storage/ })).toBeVisible();

	const treeRequest = api.requests.find(
		(request) => new URL(request.url()).pathname === '/api/locations/tree'
	);
	expect(treeRequest).toBeDefined();
	expect(new URL(treeRequest!.url()).searchParams.has('include_item_totals')).toBe(false);
});

test.describe('location cache refresh', () => {
	test('picker remembers the type and resets search', async ({ page, api }) => {
		api.on('GET', '/api/items', () => json([{ id: 'i', name: 'Satchel', quantity: 1 }]));
		await page.goto('/location');
		await page.getByRole('button', { name: /Storage/ }).click();
		await page.getByRole('button', { name: 'Select current location' }).click();
		const open = page.getByRole('button', { name: 'Place Inside a Container' });
		await open.click();
		const dialog = page.getByRole('dialog');
		await dialog.getByRole('button', { name: 'Locations', exact: true }).click();
		await dialog.getByRole('textbox').fill('absent');
		await page.keyboard.press('Escape');
		await open.click();
		await expect(dialog.getByRole('textbox')).toHaveValue('');
		await expect(dialog.getByRole('button', { name: 'Locations', exact: true })).toHaveAttribute(
			'aria-pressed',
			'true'
		);
		await dialog.getByRole('button', { name: 'Show all' }).click();
		await expect(dialog.getByText('Satchel')).toBeVisible();
	});
	test('refresh updates direct counts in browse and search', async ({ page, api }) => {
		let itemCount = 15;
		api.on('GET', '/api/locations', () => json([{ ...location(), itemCount }]));
		await page.goto('/location');
		await expect(page.getByText('15 direct units')).toBeVisible();
		itemCount = 27;
		await pullToRefresh(page);
		await expect(page.getByText('27 direct units')).toBeVisible();
		await page.getByPlaceholder('Search all locations...').fill('Storage');
		await expect(page.getByText('27 direct units')).toBeVisible();
	});

	for (const selectedName of ['New box', 'Moved box']) {
		test(`selected refresh updates containers and the path of ${selectedName}`, async ({
			page,
			api,
		}) => {
			const oldBox = { ...location('old', 'Old box'), type: 'location' };
			const newBox = { ...location('new', 'New box'), type: 'location' };
			const movedBox = { ...location('moved', 'Moved box'), type: 'location' };
			const record = { ...location('record', 'Vinyl record'), type: 'item' };
			let storage = { ...location(), children: [oldBox] };
			let other = { ...location('other', 'Other room'), children: [movedBox] };
			api.on('GET', '/api/locations/tree', () => json([storage, other]));
			// The details endpoint enriches children without the tree-only type field.
			api.on('GET', '/api/locations/loc-1', () =>
				json({
					...storage,
					children: storage.children.map((child) => location(child.id, child.name)),
				})
			);
			await page.goto('/location');
			await page.getByRole('button', { name: /Storage/ }).click();
			await page.getByRole('button', { name: 'Select current location', exact: true }).click();

			storage = { ...storage, children: [newBox, movedBox, record] };
			other = { ...other, children: [oldBox] };
			const refreshed = page.waitForResponse('**/api/tags');
			await pullToRefresh(page);
			await refreshed;
			await page.getByRole('button', { name: 'Place Inside a Container', exact: true }).click();
			const dialog = page.getByRole('dialog', { name: 'Select Container', exact: true });
			await expect(dialog.getByRole('button', { name: 'Old box', exact: true })).toHaveCount(0);
			await expect(dialog.getByRole('button', { name: 'Vinyl record', exact: true })).toHaveCount(
				0
			);
			await expect(dialog.getByRole('button', { name: 'New box', exact: true })).toBeVisible();
			await expect(dialog.getByRole('button', { name: 'Moved box', exact: true })).toBeVisible();
			await dialog.getByRole('button', { name: selectedName, exact: true }).click();
			await expect(page.getByText(`Storage / ${selectedName}`, { exact: true })).toBeVisible();
			await page.getByRole('button', { name: 'Continue to Capture', exact: true }).click();
			await expect(page.getByText(`Storage / ${selectedName}`, { exact: true })).toBeVisible();
		});
	}
});

async function pullToRefresh(page: import('@playwright/test').Page) {
	await page.evaluate(() => {
		window.scrollTo(0, 0);
		for (const [type, y] of [
			['touchstart', 0],
			['touchmove', 400],
			['touchend', 0],
		] as const) {
			const touches =
				type === 'touchend'
					? []
					: [new Touch({ identifier: 1, target: document.body, clientY: y })];
			document.body.dispatchEvent(
				new TouchEvent(type, { touches, bubbles: true, cancelable: true })
			);
		}
	});
}
test('expiry returns to direct counts without repeating a scan', async ({ page, api }) => {
	await page.clock.install();
	api.on('GET', '/api/locations', () => json([{ ...location(), itemCount: 1 }]));
	api.on('GET', '/api/locations/tree', () =>
		json([{ ...location(), totalItemCount: 2, totalItemQuantity: 2 }])
	);
	await page.goto('/location');
	await page.getByRole('button', { name: 'Calculate recursive totals' }).click();
	await expect(page.getByText('2 items')).toBeVisible();
	await page.clock.fastForward(301000);
	await expect(page.getByText('1 direct unit')).toBeVisible();
	expect(api.requests.filter((r) => r.url().includes('include_item_totals'))).toHaveLength(1);
});

test('first location is selectable while summaries wait and a warm return shares counts', async ({
	page,
	api,
}) => {
	let release!: () => void;
	const gate = new Promise<void>((resolve) => {
		release = resolve;
	});
	let calls = 0;
	api.on('GET', '/api/locations', async () => {
		calls++;
		await gate;
		return json([{ ...location(), itemCount: 42 }]);
	});
	const start = Date.now();
	await page.goto('/location');
	try {
		await page.getByRole('button', { name: /Storage/ }).click({ trial: true });
		console.info('Location selectable after', Date.now() - start, 'ms');
	} finally {
		release();
	}
	await expect(page.getByText('42 direct units')).toBeVisible();
	await page.locator('a[href="/settings"]:visible').first().click();
	await expect(page).toHaveURL(/\/settings/);
	await page.goBack();
	await expect(page.getByText('42 direct units')).toBeVisible();
	expect(calls).toBe(1);
});

test('navigation refreshes picker membership and paths without a manual refresh', async ({
	page,
	api,
}) => {
	const moved = {
		...location('box', 'Moved box'),
		type: 'location',
		children: [location('shelf', 'Top shelf')],
	};
	api.on('GET', '/api/locations/tree', () =>
		json([
			{ ...location(), children: [{ ...location('old', 'Gone'), type: 'location' }] },
			{ ...location('other', 'Other'), children: [moved] },
		])
	);
	api.on('GET', '/api/locations/loc-1', () =>
		json({ ...location(), children: [location('box', 'Moved box'), location('new', 'New box')] })
	);
	await page.goto('/location');
	await page.getByRole('button', { name: /Storage/ }).click();
	await page.getByRole('button', { name: 'Select current location' }).click();
	await page.getByRole('button', { name: 'Place Inside a Container' }).click();
	const dialog = page.getByRole('dialog');
	await expect(dialog.getByText('New box')).toBeVisible();
	await expect(dialog.getByText('Gone')).toHaveCount(0);
	await dialog.getByText('Moved box').click();
	await expect(page.getByText('Storage / Moved box', { exact: true })).toBeVisible();
	await page.getByRole('button', { name: 'Place Inside a Container' }).click();
	await dialog.getByText('Top shelf').click();
	await expect(page.getByText('Storage / Moved box / Top shelf', { exact: true })).toBeVisible();
});

test('incomplete counts leave configured-key location selection usable', async ({ page, api }) => {
	api.on('GET', '/api/locations', () => json({ code: 'LOCATION_PAGINATION_INCOMPLETE' }, 503));
	await page.goto('/location');
	await expect(page.getByText('Direct quantities unavailable')).toBeVisible();
	await page.getByRole('button', { name: /Storage/ }).click();
	await page.getByRole('button', { name: 'Select current location' }).click();
	await page.getByRole('button', { name: 'Continue to Capture' }).click();
	await expect(page).toHaveURL(/\/capture$/);
});

test('changing a picker selection keeps the child selectable if its refresh fails', async ({
	page,
	api,
}) => {
	const box = { ...location('child', 'Little box'), type: 'location' };
	const storage = { ...location(), children: [box] };
	api.on('GET', '/api/locations/tree', () => json([storage]));
	api.on('GET', '/api/locations/loc-1', () => json(storage));
	api.on('GET', '/api/locations/child', () => json({ detail: 'Unavailable' }, 503));
	api.on('GET', '/api/items', () => json([]));
	await page.goto('/location');
	await page.getByRole('button', { name: /Storage/ }).click();
	const use = page.getByRole('button', { name: 'Select current location' });
	await use.click();
	await page.getByRole('button', { name: 'Place Inside a Container' }).click();
	await page.getByRole('dialog').getByRole('button', { name: 'Little box', exact: true }).click();
	await page.getByRole('link', { name: 'Choose a different location' }).click();
	await expect(use).toContainText('Little box');
	await use.click();
	await expect(page.getByText('Little box', { exact: true })).toBeVisible();
	await page.getByRole('button', { name: 'Continue to Capture' }).click();
	await expect(page.getByText('Storage / Little box', { exact: true })).toBeVisible();
});

test('renaming a location leaves an untouched description out of the update', async ({
	page,
	api,
}) => {
	api.on('PUT', '/api/locations/loc-1', () => json(location('loc-1', 'Office')));
	await page.goto('/location');
	await page.getByRole('button', { name: /Storage/ }).click();
	await page.getByRole('button', { name: 'Select current location' }).click();
	await page.getByTitle('Edit location').click();
	await page.locator('#location-name').fill('Office');
	const update = page.waitForRequest(
		(r) => r.method() === 'PUT' && r.url().endsWith('/api/locations/loc-1')
	);
	await page.getByRole('button', { name: 'Save Changes' }).click();
	expect((await update).postDataJSON()).toEqual({ name: 'Office' });
});
