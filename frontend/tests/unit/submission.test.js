import assert from 'node:assert/strict';
import test from 'node:test';
import { loadModule } from './load-module.js';

const item = { name: 'Lamp', quantity: 1 };
async function service(itemsApi) {
	const validation = await loadModule('utils/assetId.ts');
	const { SubmissionService } = await loadModule('workflows/submission.svelte.ts', {
		...validation,
		...(await loadModule('utils/itemValidation.ts', validation)),
		itemsApi,
		$state: (value) => value,
		hasToken: () => true,
		ApiError: class extends Error {},
		log: { error() {}, warn() {}, debug() {} },
	});
	return new SubmissionService();
}
test('lost create acknowledgement is excluded from failed-only retries', async () => {
	let posts = 0;
	const scan = await service({
		create() {
			posts++;
			throw new TypeError('network');
		},
	});
	await scan.submitAll([item], 'room', null);
	assert.equal(scan.itemStatuses[0], 'unknown');
	await scan.retryFailed([item], 'room', null);
	assert.equal(posts, 1);
});
test('a failed additional photo does not skip the custom asset ID or retry the upload', async () => {
	const calls = [];
	const scan = await service({
		create: () => ({ created: [{ id: 'lamp' }] }),
		uploadAttachment() {
			calls.push('upload');
			throw new Error('lost');
		},
		update(id, data) {
			calls.push([id, data.assetId]);
			throw new Error('failed');
		},
	});
	const result = await scan.submitAll(
		[{ ...item, additionalImages: [{}], asset_id: '123' }],
		'room',
		null
	);
	assert.deepEqual(calls, ['upload', ['lamp', '000-123']]);
	assert.match(result.errors[0], /additional photos.*Asset ID/);
});
