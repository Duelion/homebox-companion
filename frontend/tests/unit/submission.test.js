import assert from 'node:assert/strict';
import test from 'node:test';
import { loadModule } from './load-module.js';

const item = { name: 'Lamp', quantity: 1 };
async function service(itemsApi, checkpoint) {
	const validation = await loadModule('utils/assetId.ts');
	const { SubmissionService } = await loadModule('workflows/submission.svelte.ts', {
		...validation,
		...(await loadModule('utils/itemValidation.ts', validation)),
		itemsApi,
		createUuidV4: () => crypto.randomUUID(),
		$state: (value) => value,
		hasToken: () => true,
		ApiError: class extends Error {},
		log: { error() {}, warn() {}, debug() {} },
	});
	return new SubmissionService(checkpoint);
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

test('mid-batch recovery checks only the interrupted row and never repeats its photos', async () => {
	const snapshots = [];
	const keys = [];
	const scan = await service(
		{
			create(body) {
				keys.push(body.submission_id);
				return { created: [{ id: 'id' + keys.length }] };
			},
		},
		async () => {
			snapshots.push(scan.snapshot());
			return true;
		}
	);
	const items = [item, { name: 'Desk', quantity: 1 }];
	await scan.submitAll(items, 'room', null);
	assert.equal(new Set(keys).size, 2);
	const interrupted = snapshots.find((s) => s.itemStatuses[1] === 'creating');
	assert.equal(interrupted.createdItemIds[0], 'id1');
	assert.equal(interrupted.submissionIds[1], keys[1]);
	const calls = [];
	const recovered = await service({
		create(body) {
			calls.push(body);
			return { status: 'completed', created: [{ id: 'id2' }] };
		},
	});
	recovered.restore(interrupted);
	await recovered.retryFailed(items, 'room', null, true);
	assert.equal(calls.length, 1);
	assert.equal(calls[0].lookup_only, true);
	assert.equal(calls[0].submission_id, keys[1]);
	assert.deepEqual(recovered.snapshot().createdItemIds, { 0: 'id1', 1: 'id2' });
	assert.equal(recovered.itemStatuses[1], 'partial_success');
});
test('a failed preflight save prevents a create without a recovery key', async () => {
	let posts = 0;
	const scan = await service(
		{
			create() {
				posts++;
			},
		},
		async () => false
	);
	const result = await scan.submitAll([item], 'room', null);
	assert.match(result.errors[0], /browser storage/);
	assert.equal(posts, 0);
});

test('the persisted review identity is reused on first submission and rotated after rejection', async () => {
	const keys = [];
	const row = { ...item, reviewId: crypto.randomUUID() };
	const api = {
		create(body) {
			keys.push(body.submission_id);
			return { created: [], errors: ['Rejected'] };
		},
	};
	const scan = await service(api);
	await scan.submitAll([row], 'room', null);
	await (await service(api)).submitAll([row], 'room', null);
	await scan.retryFailed([row], 'room', null);
	assert.deepEqual(keys.slice(0, 2), [row.reviewId, row.reviewId]);
	assert.notEqual(keys[2], row.reviewId);
});

test('result thumbnails stay available until replacement or reset', async (t) => {
	const revoked = [];
	t.mock.method(URL, 'revokeObjectURL', (url) => revoked.push(url));
	t.mock.method(URL, 'createObjectURL', () => 'blob:thumbnail');
	const scan = await service({
		create: () => ({ created: [{ id: 'lamp' }] }),
		uploadAttachment: () => ({}),
	});
	const items = [{ ...item, originalFile: new File(['photo'], 'test.jpg') }];
	await scan.submitAll(items, 'room', null);
	scan.saveResult(items, 'Storage', 'room');
	assert.deepEqual(revoked, []);
	scan.saveResult(items, 'Storage', 'room');
	assert.deepEqual(revoked, ['blob:thumbnail']);
	scan.reset();
	assert.deepEqual(revoked, ['blob:thumbnail', 'blob:thumbnail']);
});

test('a lost primary upload reports skipped additional photos without recreating the item', async () => {
	let uploads = 0;
	const scan = await service({
		create: () => ({ created: [{ id: 'lamp' }] }),
		uploadAttachment() {
			uploads++;
			throw new Error('lost');
		},
	});
	const result = await scan.submitAll(
		[{ ...item, originalFile: {}, additionalImages: [{}] }],
		'room',
		null
	);
	assert.equal(uploads, 1);
	assert.match(result.errors[0], /Additional photos were not uploaded/);
	assert.equal(scan.itemStatuses[0], 'partial_success');
});
